"""Direct stage edits: reopening an earlier stage and editing the current one outside a turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import ValidationError

from brainstorm_agent.core.answers import mark_unknown
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.facts import (
    changed_fields,
    current_facts,
    distinct_facts,
    retouched_fields,
    statement_key,
    without_outdated,
)
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    FactItem,
    PendingHumanReview,
    StageState,
    StageValidationResult,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.quality_rules import concrete
from brainstorm_agent.core.question_help import apply_help
from brainstorm_agent.core.risk_answers import reconcile_manual_risks
from brainstorm_agent.core.risk_provenance import (
    REGISTER,
    coverage_choices,
    retained_gaps,
    scoped_facts,
    settled_attributes,
)
from brainstorm_agent.core.stage_contracts import STAGE_MODELS
from brainstorm_agent.exceptions import ConflictError
from brainstorm_agent.graph.nodes import apply_stage_rules, follow_collections
from brainstorm_agent.services.markdown import MISSING_FIELD, format_field_value

if TYPE_CHECKING:
    from brainstorm_agent.core.application import SessionOverview, StagePatch
    from brainstorm_agent.services.session_service import SessionService


class StageEditService:
    """Stage changes a user makes by hand, under the session lock, without a model call."""

    def __init__(self, session: SessionService) -> None:
        """Bind the edits to the owner-checked session service.

        Args:
            session (SessionService): Service holding the repositories, the lock and the renderer.
        """
        self.session = session

    def reopen_stage(self, session_id: str, stage: Stage) -> SessionOverview:
        """Reopen an earlier visited stage and invalidate all downstream state.

        Args:
            session_id (str): Owned session.
            stage (Stage): Previously visited stage.

        Returns:
            SessionOverview: Reopened state.

        Raises:
            ConflictError: The session is archived or the target is not an earlier visited stage.
        """
        self.session.require_owned(session_id)
        with self.session.lock_manager.lock(session_id):
            record = self.session.require_owned(session_id)
            state = self.session.sessions.to_state(record)
            self.session.require_active(state)
            ordered = Stage.ordered()
            if stage.value not in state.stage_states or ordered.index(stage) >= ordered.index(
                state.current_stage,
            ):
                message = "Only an earlier visited stage can be reopened."
                raise ConflictError(message)
            state.invalidate_after(stage)
            state.current_stage = stage
            state.pending_human_review = None
            state.stage_states[stage.value].stage_is_clear_enough = False
            self.session.sessions.save_state(session_id, state)
            self.session.db_session.commit()
            return self.session.get_session(session_id)

    @staticmethod
    def check_sent_facts(current: StageState, patch: StagePatch) -> None:
        """Check the facts an edit sends, before the state reads them.

        A fact naming a field the stage does not have is refused. A fact sent back by id and text,
        its field left out, gets the field it was stored with.

        Args:
            current (StageState): Stage before the edit.
            patch (StagePatch): The edit, its facts updated in place.

        Raises:
            ConflictError: A fact sent names a field the stage does not have.
        """
        names = STAGE_MODELS[current.stage].model_fields
        stored = {(item.id, statement_key(item.statement)): item.field for item in current.facts}
        for item in patch.items.get("facts", []):
            if not isinstance(item, dict):
                continue
            if "field" not in item:
                fact_id, statement = item.get("id"), item.get("statement")
                if isinstance(fact_id, str) and isinstance(statement, str):
                    key = (fact_id, statement_key(statement))
                    if key in stored:
                        item["field"] = stored[key]
                continue
            field = item["field"]
            if field is not None and (not isinstance(field, str) or field not in names):
                message = "A fact names a field the stage does not have."
                raise ConflictError(message)

    @staticmethod
    def edited_facts(before: StageState, after: StageState, *, sent: bool) -> list[FactItem]:
        """Keep the facts that still state the current value of their field after an edit.

        A fact on a field the edit changes goes, even when the client sends the facts back as it
        read them. Fields change as for a turn (`changed_fields`): adding an item to a collection
        merged by id keeps the facts on the others.

        Args:
            before (StageState): Stage before the edit.
            after (StageState): Validated stage after the edit.
            sent (bool): Whether the edit replaces the facts.

        Returns:
            list[FactItem]: Facts to store.
        """
        names = type(before.extracted_fields).model_fields
        changed = changed_fields(before.extracted_fields, after.extracted_fields)
        if not sent:
            return [f for f in current_facts(before.facts, names, changed) if not f.risk_ref] + scoped_facts(
                after,
                before.facts,
            )
        retouched = retouched_fields(before.extracted_fields, after.extracted_fields)
        kept = distinct_facts(without_outdated(after.facts, before.facts, names, changed, retouched))
        return [f for f in kept if not f.risk_ref] + scoped_facts(after, after.facts)

    @staticmethod
    def settle_edited_fields(before: StageState, after: StageState) -> None:
        """Treat the fields an edit set as stated by the user, as a turn would.

        A field the edit fills with a usable value, where it held none or a placeholder such as
        `TBD`, no longer needs its questions or its missing-field note: they asked for a value the
        user has now written, and the facts the stage held on it give way. A partly covered field
        the edit rewrites with a usable value no longer needs its questions either. A field the edit
        changes loses its partial-coverage reason and, when its value is usable, gets a fact
        stating it: a fact in the `<field>: <value>` form with another value, or on a field left
        without a usable value, gives way, and one stating it otherwise is kept instead. A
        collection the edit only adds to keeps the facts on its items; the fact stating its whole
        former value follows the new one.

        Args:
            before (StageState): Stage before the edit.
            after (StageState): Validated stage after the edit; updated in place.
        """
        names = type(before.extracted_fields).model_fields
        old = before.extracted_fields.model_dump(mode="json")
        new = after.extracted_fields.model_dump(mode="json")
        filled = {name for name in names if not concrete(old.get(name)) and concrete(new.get(name))}
        # Rewriting a partly covered value states what was missing from it, as filling it does.
        rewritten = {
            name
            for name in before.partial_fields
            if name in names and old.get(name) != new.get(name) and concrete(new.get(name))
        }
        after.partial_fields = {
            key: value for key, value in after.partial_fields.items() if old.get(key) == new.get(key)
        }
        if gap := before.partial_fields.get(REGISTER):
            gaps = retained_gaps(before, after)
            detail = (gap.detail or "").strip() or None
            unchanged = old.get(REGISTER) == new.get(REGISTER)
            if unchanged and gap.status is PartialStatus.PROPOSED:
                after.partial_fields[REGISTER] = gap.model_copy(update={"risk_gaps": gaps, "detail": detail})
            elif gaps or detail:
                after.partial_fields[REGISTER] = PartialCoverage(detail=detail, risk_gaps=gaps)
            else:
                after.partial_fields.pop(REGISTER, None)

        # The register is a collection. Only an explicit attribute reference
        # can associate an ordinary question with the edit that answered it.
        settled = settled_attributes(before, after)
        answered = (filled | rewritten) - {REGISTER}
        helped = {item.question_id: item.field for item in after.question_help}
        after.open_questions = [
            q
            for q in after.open_questions
            if q.field not in answered
            and helped.get(q.id) not in answered
            and not (
                q.field == REGISTER
                and q.risk_ref
                and not q.unknown
                and (q.risk_ref.risk_id, q.risk_ref.attribute) in settled
            )
        ]
        after.uncertainties = [
            note
            for note in after.uncertainties
            if (missing := MISSING_FIELD.match(note)) is None or missing.group(1) not in filled
        ]
        # The text of each field the edit wrote; None for one left without a usable value.
        texts = {
            name: format_field_value(new[name]) if concrete(new.get(name)) else None
            for name in changed_fields(before.extracted_fields, after.extracted_fields) | filled
        }
        # What the stage said of a field while it had no value no longer holds once it has one.
        stale = {
            (fact.bound_to(names).field, statement_key(fact.statement))
            for fact in before.facts
            if fact.bound_to(names).field in filled
        }
        kept = [
            fact
            for fact in after.facts
            if not _states_another_value(bound := fact.bound_to(names), texts)
            and (bound.field, statement_key(bound.statement)) not in stale
        ]
        # A collection the edit only adds to is stated too when no fact on it remains.
        texts |= {
            name: format_field_value(new[name])
            for name in names
            if name not in texts and old.get(name) != new.get(name) and concrete(new.get(name))
        }
        stated = {fact.bound_to(names).field for fact in kept}
        after.facts = distinct_facts([
            *follow_collections(kept, before.extracted_fields, after.extracted_fields),
            *(
                FactItem(statement=f"{name}: {text}", field=name)
                for name in sorted(texts)
                if (text := texts[name]) is not None and name not in stated
            ),
        ])

    def edit_stage(self, session_id: str, stage: Stage, patch: StagePatch) -> SessionOverview:
        """Edit current stage fields/items and regenerate a validated document.

        Args:
            session_id (str): Owned session.
            stage (Stage): Active stage; reopen earlier stages first.
            patch (StagePatch): Supplied field values and replacement collections.

        Returns:
            SessionOverview: Revalidated state.

        Raises:
            ConflictError: The session is archived or an edit violates the typed contract.
            stage_changed: The stage is not the current one.
        """
        self.session.require_owned(session_id)
        with self.session.lock_manager.lock(session_id):
            record = self.session.require_owned(session_id)
            state = self.session.sessions.to_state(record)
            self.session.require_active(state)
            if stage != state.current_stage:
                message = "Reopen the stage before editing it."
                raise ConflictError.stage_changed(message)
            before = state.stage_states.get(stage.value, StageState(stage=stage))
            data = before.model_dump()
            data["extracted_fields"].update(patch.fields)
            if patch.items.keys() - {"facts", "assumptions", "decisions", "risks"}:
                message = "Unknown item collection."
                raise ConflictError(message)
            self.check_sent_facts(before, patch)
            data.update(patch.items)
            try:
                current = StageState.model_validate(data)
            except ValidationError as exc:
                message = "Edit does not match the stage contract."
                raise ConflictError(message) from exc
            if "pitch_summary" in patch.fields:
                current.user_pitch = patch.fields["pitch_summary"] or ""
            reconcile_manual_risks(before, current)
            current.facts = self.edited_facts(before, current, sent="facts" in patch.items)
            self.settle_edited_fields(before, current)
            analysis_data = {
                key: value
                for key, value in current.model_dump().items()
                if key in AssistantAnalysis.model_fields and key != "partial_fields"
            }
            analysis_data["partial_fields"] = [
                {"field": key, **value.model_dump()} for key, value in current.partial_fields.items()
            ]
            validated = apply_stage_rules(
                {
                    "session_id": session_id,
                    "current_stage": stage.value,
                    "session_state": state.model_dump(mode="json"),
                    "user_message": "",
                    "analysis": analysis_data,
                },
                pitch_text=current.user_pitch,
            )
            analysis = AssistantAnalysis.model_validate(validated["analysis"])
            validation = StageValidationResult.model_validate(validated["validation"])
            mark_unknown(analysis.open_questions, {q.id for q in current.open_questions if q.unknown})
            # Rebuilt gate questions get the help the user already asked for.
            language = session_language("", state.transcript)
            current.question_help = apply_help(
                analysis.open_questions,
                current.question_help,
                language=language,
            )
            coverage_choices(analysis.open_questions, current.partial_fields.get(REGISTER), language)
            current.open_questions = analysis.open_questions
            current.coverage = validation.coverage
            current.readiness = validation.readiness
            current.stage_is_clear_enough = validation.stage_is_clear_enough
            current.transition_decision_reason = validation.transition_decision_reason
            current.stale = False
            latest = self.session.research.reconcile_framing(session_id, current, language)
            document = self.session.render_new_document(state, current, language, latest)
            state.stage_states[stage.value] = current
            state.pending_human_review = (
                PendingHumanReview(
                    from_stage=stage,
                    to_stage=stage.next_stage(),
                    summary=current.summary,
                    transition_decision_reason=current.transition_decision_reason,
                )
                if self.session.settings.require_human_validation_for_transitions
                and current.stage_is_clear_enough
                and stage.next_stage() is not None
                else None
            )
            self.session.documents.create_version(document)
            self.session.open_questions.sync_stage_questions(
                session_id=session_id,
                stage=stage,
                questions=current.open_questions,
            )
            self.session.sessions.save_state(session_id, state)
            self.session.db_session.commit()
            return self.session.get_session(session_id)


def _states_another_value(fact: FactItem, texts: dict[str, str | None]) -> bool:
    """Tell whether a fact in the `<field>: <value>` form states another value than the one written.

    Args:
        fact (FactItem): Fact, bound to its field.
        texts (dict[str, str | None]): New value text of each field the edit wrote, None for one
            left without a usable value.

    Returns:
        bool: True when the fact names a written field in its generated form with other words, or
            any words when the field has no usable value.
    """
    if fact.field not in texts or not fact.statement.startswith(f"{fact.field}: "):
        return False
    text = texts[fact.field]
    return text is None or statement_key(fact.statement.removeprefix(f"{fact.field}: ")) != statement_key(
        text,
    )
