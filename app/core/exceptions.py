class AppError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

class PlatformNotSupportedError(AppError):
    status_code = 404
    code = "platform_not_supported"

class RequestValidationError(AppError):
    status_code = 422
    code = "invalid_request"

class JobNotFoundError(AppError):
    status_code = 404
    code = "job_not_found"

class ScrapingError(AppError):
    status_code = 502
    code = "scraping_failed"

class JobCancelledError(AppError):
    """Raised from inside a running job (e.g. a long login wait) when its
    cancellation was requested; the orchestrator marks the job cancelled."""
    status_code = 409
    code = "job_cancelled"

class PlatformNotImplementedError(AppError):
    status_code = 501
    code = "platform_not_implemented"

class ReportNotFoundError(AppError):
    status_code = 404
    code = "report_not_found"

class SummaryNotFoundError(AppError):
    status_code = 404
    code = "summary_not_found"

class ArtifactNotFoundError(AppError):
    status_code = 404
    code = "artifact_not_found"

class NoDataError(AppError):
    status_code = 422
    code = "no_data_for_filters"

class ReportGenerationError(AppError):
    status_code = 500
    code = "report_generation_failed"

class ChallengeNotFoundError(AppError):
    status_code = 404
    code = "captcha_challenge_not_found"

class ReportCatalogNotFoundError(AppError):
    """A report module or section id that has no database record."""
    status_code = 404
    code = "report_catalog_not_found"

class ReportCatalogConflictError(AppError):
    """A module/section change that would duplicate an id or orphan records
    still referencing it (e.g. deleting a section a report still uses)."""
    status_code = 409
    code = "report_catalog_conflict"

class ReportCatalogValidationError(AppError):
    """A module/section/report-section request the catalog cannot accept
    (unknown handler, wrong report domain, inactive section, ...)."""
    status_code = 422
    code = "report_catalog_invalid"

class NewsConfigNotFoundError(AppError):
    status_code = 404
    code = "news_config_not_found"

class GuidanceNotFoundError(AppError):
    """A guidance document or spec id that has no database record."""
    status_code = 404
    code = "guidance_not_found"

class GuidanceValidationError(AppError):
    """An uploaded document or requested action the guidance KB cannot accept
    (bad file type, too large, invalid status transition, ...)."""
    status_code = 422
    code = "guidance_invalid"
