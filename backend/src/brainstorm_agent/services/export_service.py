"""Owner-scoped document comparisons and session exports."""

from __future__ import annotations

import difflib
import io
import zipfile
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.application import BacklogExport, DocumentDiff, SliceSpecsExport
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.partial_coverage import proposed_fields
from brainstorm_agent.core.stage_contracts import DeliveryFields
from brainstorm_agent.core.vocabulary import stage_heading
from brainstorm_agent.exceptions import ConflictError, NotFoundError
from brainstorm_agent.services.delivery import export_backlog_json, export_slice_specs

# Header of the consolidated export, in each session language.
EXPORT_WORDS = {
    Language.EN: {
        "session": "Session",
        "current_stage": "Current stage",
        "review": "Waiting for a human review",
        "summary": "Conversation",
        "messages": "Messages",
        "questions": "Open questions",
        "yes": "yes",
        "no": "no",
        "stale_tag": "to review",
        "stale": "To review: an earlier stage changed after this one was written. Do not rely on it "
        "until this stage is validated again.",
    },
    Language.FR: {
        "session": "Session",
        "current_stage": "Étape en cours",
        "review": "En attente d'une validation humaine",
        "summary": "Conversation",
        "messages": "Messages",
        "questions": "Questions ouvertes",
        "yes": "oui",
        "no": "non",
        "stale_tag": "à revoir",
        "stale": "À revoir\u00a0: une étape précédente a changé depuis sa rédaction. Ne pas s'y fier "
        "avant qu'elle soit de nouveau validée.",
    },
}

if TYPE_CHECKING:
    from brainstorm_agent.core.models import SessionOverview, StepDocument
    from brainstorm_agent.services.session_service import SessionService


class ExportService:
    """Generate exports from the session's authorized data."""

    def __init__(self, session: SessionService) -> None:
        """Use the session's existing owner checks and repositories.

        Args:
            session (SessionService): Owner-scoped application service.
        """
        self.session = session

    def _latest_documents(self, overview: SessionOverview) -> list[StepDocument]:
        """Return the document of each visited stage that the session read holds, in stage order.

        Args:
            overview (SessionOverview): Session read for this export, with its document versions.

        Returns:
            list[StepDocument]: The version the read names for each stage, whatever the dates of
                the versions; a version written after the read is left out.
        """
        latest = {
            item.stage: item
            for item in self.session.documents.list_all(overview.session_id)
            if item.version == overview.document_versions.get(item.stage.value)
        }
        return [
            self.session.renderer.present(latest[stage], overview.language)
            for stage in Stage.ordered()
            if stage in latest
        ]

    @staticmethod
    def _stale_stages(overview: SessionOverview) -> set[Stage]:
        """Return the stale stages: written on an earlier stage that changed since (a reopening, a benchmark).

        Args:
            overview (SessionOverview): Session read for this export.

        Returns:
            set[Stage]: Stages waiting to be validated again.
        """
        return {Stage(key) for key, item in overview.stage_states.items() if item.stale}

    @staticmethod
    def _stage_document(document: StepDocument, language: Language, *, stale: bool) -> str:
        """Write a stage document for people, marked when its stage is stale.

        Args:
            document (StepDocument): Latest document of the stage.
            language (Language): Session language.
            stale (bool): Whether the stage waits to be validated again.

        Returns:
            str: The document in the session language, opening with a warning when stale.
        """
        text = document.markdown.rstrip("\n")
        return f"> {EXPORT_WORDS[language]['stale']}\n\n{text}" if stale else text

    def export_markdown(self, session_id: str) -> str:
        """Export the latest session documents into one Markdown artifact, in the session language.

        Args:
            session_id (str): Owned session.

        Returns:
            str: Consolidated Markdown export, with labels for people instead of field names.
        """
        overview, messages = self.session.read_session(session_id)
        return self._consolidated(
            overview,
            messages,
            self._latest_documents(overview),
            self._stale_stages(overview),
        )

    def _consolidated(
        self,
        overview: SessionOverview,
        messages: int,
        documents: list[StepDocument],
        stale: set[Stage],
    ) -> str:
        """Write the consolidated Markdown export from one reading of the session.

        Args:
            overview (SessionOverview): Session read for this export.
            messages (int): Number of messages of that session read.
            documents (list[StepDocument]): Latest document of each visited stage.
            stale (set[Stage]): Stages waiting to be validated again.

        Returns:
            str: Consolidated Markdown export, with labels for people instead of field names.
        """
        language = overview.language
        words = EXPORT_WORDS[language]
        colon = ":" if language is Language.EN else "\u00a0:"
        sections = [
            f"# {overview.title}",
            "",
            f"- {words['session']}{colon} `{overview.session_id}`",
            f"- {words['current_stage']}{colon} {stage_heading(overview.current_stage, language)}",
            f"- {words['review']}{colon} {words['yes'] if overview.pending_human_review else words['no']}",
            "",
            f"## {words['summary']}",
            "",
            f"- {words['messages']}{colon} {messages}",
            f"- {words['questions']}{colon} {len(overview.open_questions)}",
            "",
        ]
        for document in documents:
            # A stage written on an earlier stage reopened since is marked, never shown as current.
            tag = f" ({words['stale_tag']})" if document.stage in stale else ""
            sections.extend(
                [
                    f"## {stage_heading(document.stage, language)}{tag}",
                    "",
                    self._stage_document(document, language, stale=document.stage in stale),
                    "",
                ],
            )
        return "\n".join(sections).strip() + "\n"

    def export_json(self, session_id: str) -> dict[str, object]:
        """Export a full structured session snapshot.

        Args:
            session_id (str): Owned session.

        Returns:
            dict[str, object]: Structured export payload.
        """
        overview = self.session.get_session(session_id)
        return {
            "benchmarks": [
                item.model_dump(mode="json") for item in self.session.research.list_benchmarks(session_id)
            ],
            "session": overview.model_dump(mode="json"),
            "messages": [item.model_dump(mode="json") for item in self.session.list_messages(session_id)],
            "documents": [
                item.model_dump(mode="json")
                for item in self.session.list_documents(session_id, language=overview.language)
            ],
            "human_reviews": [
                item.model_dump(mode="json") for item in self.session.list_human_reviews(session_id)
            ],
        }

    def document_diff(
        self,
        session_id: str,
        stage: Stage,
        from_version: int,
        to_version: int,
    ) -> DocumentDiff:
        """Compare immutable versions within one owned stage.

        Args:
            session_id (str): Owned session.
            stage (Stage): Document stage.
            from_version (int): Source version.
            to_version (int): Target version.

        Returns:
            DocumentDiff: Unified diff.

        Raises:
            NotFoundError: Either version is missing.
        """
        overview = self.session.get_session(session_id)
        versions = {
            item.version: item for item in self.session.documents.list_all(session_id) if item.stage == stage
        }
        if from_version not in versions or to_version not in versions:
            message = "Document version was not found."
            raise NotFoundError(message)
        before, after = versions[from_version], versions[to_version]
        language = Language.EN if before.snapshot is None or after.snapshot is None else overview.language
        before = self.session.renderer.present(before, language)
        after = self.session.renderer.present(after, language)
        diff = "".join(
            difflib.unified_diff(
                [f"{line}\n" for line in before.markdown.splitlines()],
                [f"{line}\n" for line in after.markdown.splitlines()],
                fromfile=str(from_version),
                tofile=str(to_version),
            ),
        )
        return DocumentDiff(stage=stage, from_version=from_version, to_version=to_version, diff=diff)

    @staticmethod
    def _delivery_context(overview: SessionOverview) -> tuple[DeliveryFields, dict[str, Any]]:
        """Give the delivery data and previous stage fields of one session read.

        Args:
            overview (SessionOverview): Session read for this export.

        Returns:
            tuple[DeliveryFields, dict[str, Any]]: Domain export inputs.

        Raises:
            ConflictError: Delivery state is missing, stale, failing its gate or still a proposal.
        """
        delivery = overview.stage_states.get(Stage.STAGE_7_DELIVERY_SLICING.value)
        if (
            delivery is None
            or delivery.stale
            or not delivery.stage_is_clear_enough
            or proposed_fields(delivery.partial_fields)
        ):
            message = "Delivery slicing must be completed and revalidated before export."
            raise ConflictError(message)
        fields = DeliveryFields.model_validate(delivery.extracted_fields.model_dump())
        previous = {
            key: item.extracted_fields.model_dump(exclude_none=True)
            for key, item in overview.stage_states.items()
            if key != Stage.STAGE_7_DELIVERY_SLICING.value
        }
        return fields, previous

    def export_backlog(self, session_id: str) -> BacklogExport:
        """Export authoritative slice assignments, dependencies and waves.

        Args:
            session_id (str): Owned session.

        Returns:
            BacklogExport: Domain-validated delivery backlog, refused with `ConflictError` when the
                delivery plan fails its deterministic checks.
        """
        return self._backlog(self.session.get_session(session_id))

    def _backlog(self, overview: SessionOverview) -> BacklogExport:
        """Export the backlog of one session read.

        Args:
            overview (SessionOverview): Session read for this export.

        Returns:
            BacklogExport: Domain-validated delivery backlog.

        Raises:
            ConflictError: The delivery plan fails its deterministic checks.
        """
        fields, previous = self._delivery_context(overview)
        try:
            return BacklogExport.model_validate_json(export_backlog_json(fields, previous))
        except ValueError as exc:
            message = "Delivery plan is not ready for export."
            raise ConflictError(message) from exc

    def export_slice_specs(self, session_id: str) -> SliceSpecsExport:
        """Export one Markdown specification per domain-validated slice.

        Args:
            session_id (str): Owned session.

        Returns:
            SliceSpecsExport: Slice filename to specification mapping, each in the session language,
                refused with `ConflictError` when the delivery plan fails its deterministic checks.
        """
        return self._slice_specs(self.session.get_session(session_id))

    def _slice_specs(self, overview: SessionOverview) -> SliceSpecsExport:
        """Export the slice specifications of one session read.

        Args:
            overview (SessionOverview): Session read for this export.

        Returns:
            SliceSpecsExport: Slice filename to specification mapping, each in the session language.

        Raises:
            ConflictError: The delivery plan fails its deterministic checks.
        """
        fields, previous = self._delivery_context(overview)
        language = overview.language
        try:
            return SliceSpecsExport(specs=export_slice_specs(fields, previous, language))
        except ValueError as exc:
            message = "Delivery plan is not ready for export."
            raise ConflictError(message) from exc

    def export_archive(self, session_id: str) -> bytes:
        """Bundle the session documents into one ZIP archive.

        The delivery files are left out while the delivery plan cannot be exported.

        Args:
            session_id (str): Owned session.

        Returns:
            bytes: ZIP with the consolidated document, the latest document of each visited stage, both
                in the session language, and the slice specifications and backlog of an exportable
                delivery plan.
        """
        # One reading of the session for every file: they agree on what each stage holds.
        overview, messages = self.session.read_session(session_id)
        documents = self._latest_documents(overview)
        stale = self._stale_stages(overview)
        files = {"framing.md": self._consolidated(overview, messages, documents, stale)}
        language = overview.language
        for document in documents:
            files[f"stages/{document.stage.value}.md"] = (
                self._stage_document(document, language, stale=document.stage in stale) + "\n"
            )
        with suppress(ConflictError):
            backlog = self._backlog(overview)
            specs = self._slice_specs(overview).specs
            files |= {f"delivery/slices/{name}": content for name, content in specs.items()}
            files["delivery/backlog.json"] = backlog.model_dump_json(indent=2) + "\n"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return buffer.getvalue()
