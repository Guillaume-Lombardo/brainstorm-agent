"""Owner-scoped document comparisons and session exports."""

from __future__ import annotations

import difflib
import io
import zipfile
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.application import BacklogExport, DocumentDiff, SliceSpecsExport
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.gate_questions import proposed_fields
from brainstorm_agent.core.stage_contracts import DeliveryFields
from brainstorm_agent.exceptions import ConflictError, NotFoundError
from brainstorm_agent.services.delivery import export_backlog_json, export_slice_specs

if TYPE_CHECKING:
    from brainstorm_agent.core.models import StepDocument
    from brainstorm_agent.services.session_service import SessionService


class ExportService:
    """Generate exports from the session's authorized data."""

    def __init__(self, session: SessionService) -> None:
        """Use the session's existing owner checks and repositories.

        Args:
            session (SessionService): Owner-scoped application service.
        """
        self.session = session

    def _latest_documents(self, session_id: str) -> list[StepDocument]:
        """Return the latest document of each visited stage, in stage order.

        Args:
            session_id (str): Owned session.

        Returns:
            list[StepDocument]: At most one document per stage.
        """
        latest = {item.stage: item for item in self.session.list_documents(session_id)}
        return [latest[stage] for stage in Stage.ordered() if stage in latest]

    def export_markdown(self, session_id: str) -> str:
        """Export the latest session documents into one Markdown artifact.

        Args:
            session_id (str): Owned session.

        Returns:
            str: Consolidated Markdown export.
        """
        overview = self.session.get_session(session_id)
        messages = self.session.list_messages(session_id)
        documents = self._latest_documents(session_id)
        sections = [
            "# Brainstorm Session Export",
            "",
            f"- Session ID: `{overview.session_id}`",
            f"- Current stage: `{overview.current_stage.value}`",
            f"- Pending human review: `{bool(overview.pending_human_review)}`",
            "",
            "## Conversation Summary",
            "",
            f"- Message count: `{len(messages)}`",
            f"- Open questions: `{len(overview.open_questions)}`",
            "",
        ]
        for document in documents:
            sections.extend(
                [
                    f"## {document.stage.label}",
                    "",
                    document.markdown.strip(),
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
            "documents": [item.model_dump(mode="json") for item in self.session.list_documents(session_id)],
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
        versions = {
            item.version: item for item in self.session.list_documents(session_id) if item.stage == stage
        }
        if from_version not in versions or to_version not in versions:
            message = "Document version was not found."
            raise NotFoundError(message)
        diff = "".join(
            difflib.unified_diff(
                versions[from_version].markdown.splitlines(keepends=True),
                versions[to_version].markdown.splitlines(keepends=True),
                fromfile=str(from_version),
                tofile=str(to_version),
            ),
        )
        return DocumentDiff(stage=stage, from_version=from_version, to_version=to_version, diff=diff)

    def _delivery_context(self, session_id: str) -> tuple[DeliveryFields, dict[str, Any]]:
        """Load owned delivery data and previous stage fields.

        Args:
            session_id (str): Owned session.

        Returns:
            tuple[DeliveryFields, dict[str, Any]]: Domain export inputs.

        Raises:
            ConflictError: Delivery state is missing, stale, failing its gate or still a proposal.
        """
        state = self.session.sessions.to_state(self.session.require_owned(session_id))
        delivery = state.stage_states.get(Stage.STAGE_7_DELIVERY_SLICING.value)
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
            for key, item in state.stage_states.items()
            if key != Stage.STAGE_7_DELIVERY_SLICING.value
        }
        return fields, previous

    def export_backlog(self, session_id: str) -> BacklogExport:
        """Export authoritative slice assignments, dependencies and waves.

        Args:
            session_id (str): Owned session.

        Returns:
            BacklogExport: Domain-validated delivery backlog.

        Raises:
            ConflictError: The delivery plan fails its deterministic checks.
        """
        fields, previous = self._delivery_context(session_id)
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
            SliceSpecsExport: Slice filename to specification mapping.

        Raises:
            ConflictError: The delivery plan fails its deterministic checks.
        """
        fields, previous = self._delivery_context(session_id)
        try:
            return SliceSpecsExport(specs=export_slice_specs(fields, previous))
        except ValueError as exc:
            message = "Delivery plan is not ready for export."
            raise ConflictError(message) from exc

    def export_archive(self, session_id: str) -> bytes:
        """Bundle the session documents into one ZIP archive.

        The delivery files are left out while the delivery plan cannot be exported.

        Args:
            session_id (str): Owned session.

        Returns:
            bytes: ZIP with the consolidated document, the latest document of each visited stage,
                and the slice specifications and backlog of an exportable delivery plan.
        """
        files = {"framing.md": self.export_markdown(session_id)}
        for document in self._latest_documents(session_id):
            files[f"stages/{document.stage.value}.md"] = document.markdown.strip() + "\n"
        with suppress(ConflictError):
            backlog = self.export_backlog(session_id)
            specs = self.export_slice_specs(session_id).specs
            files |= {f"delivery/slices/{name}": content for name, content in specs.items()}
            files["delivery/backlog.json"] = backlog.model_dump_json(indent=2) + "\n"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return buffer.getvalue()
