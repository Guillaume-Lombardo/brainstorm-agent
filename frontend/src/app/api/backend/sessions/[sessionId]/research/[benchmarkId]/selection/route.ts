import { BackendError } from "@/lib/backend";
import { json, readJsonObject, withCaller } from "@/lib/backend/route";
export const dynamic = "force-dynamic";
export async function PATCH(
  request: Request,
  context: RouteContext<"/api/backend/sessions/[sessionId]/research/[benchmarkId]/selection">,
) {
  const { sessionId, benchmarkId } = await context.params;
  return withCaller(request, async (caller, backend) => {
    const body = await readJsonObject(request);
    const ids = (value: unknown): value is string[] =>
      Array.isArray(value) && value.every((id) => typeof id === "string");
    // `read_ids`, optional: the selection the tab read, so another tab's save is not overwritten.
    if (!ids(body.selected_ids) || (body.read_ids != null && !ids(body.read_ids)))
      throw new BackendError("validation_error", "Sélection invalide.");
    return json(
      await backend.selectResearch(
        caller,
        sessionId,
        benchmarkId,
        body.selected_ids,
        body.read_ids ?? undefined,
      ),
    );
  });
}
