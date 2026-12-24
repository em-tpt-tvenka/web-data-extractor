"""Repositories for the dedicated reporting collections. The original scraped
collections (records/products/reviews/retailers) are never written here."""

REPORTS = "reports"
REPORT_SUMMARIES = "report_summaries"
REPORT_INSIGHTS = "report_insights"
REPORT_ARTIFACTS = "report_artifacts"
REPORT_REVIEW_SENTIMENTS = "report_review_sentiments"

# Report configuration catalog -- the single source of truth for which
# analysis modules/sections exist (see app/reporting/catalog/).
REPORT_MODULES = "report_modules"
REPORT_SECTIONS = "report_sections"
# One document per (report, section): which sections a report contains, in
# which order, with which per-report settings.
REPORT_SECTION_CONFIGS = "report_section_configs"
# Applied reporting data migrations (one document per migration id).
REPORTING_MIGRATIONS = "reporting_migrations"

# Report Guidance Knowledge Base -- uploaded reference reports/templates, the
# versioned structured specs drafted from them, and their retrieval chunks.
REPORT_GUIDANCE_DOCUMENTS = "report_guidance_documents"
REPORT_GUIDANCE_SPECS = "report_guidance_specs"
REPORT_GUIDANCE_CHUNKS = "report_guidance_chunks"
