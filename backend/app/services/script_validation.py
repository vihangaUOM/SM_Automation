from backend.app.models.research import ResearchReport
from backend.app.schemas.script import ScriptDraft


class ScriptValidationError(ValueError):
    pass


def validate_script_sources(
    draft: ScriptDraft,
    report: ResearchReport,
) -> None:
    report_claims = {
        claim.id: claim
        for claim in report.claims
    }
    requested_claim_ids = set(draft.hook_claim_ids)
    for scene in draft.scenes:
        requested_claim_ids.update(scene.claim_ids)

    if not requested_claim_ids.issubset(report_claims):
        raise ScriptValidationError(
            "Script references claims that are not in the selected research report."
        )
    if any(not report_claims[claim_id].sources for claim_id in requested_claim_ids):
        raise ScriptValidationError(
            "Every script claim must have at least one supporting research source."
        )
