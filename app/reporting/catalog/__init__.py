"""Report configuration catalog.

Which analysis modules and sections exist, their names, descriptions, order,
grouping and settings live in MongoDB (``report_modules`` /
``report_sections``); which sections each report contains lives in
``report_section_configs``. Nothing in the runtime code lists them.

What stays in code is the analysis itself: every section record names an
``handler`` registered in :mod:`app.reporting.catalog.handlers`, which is
the existing Python analytics + rendering for that kind of section. A new
section is a new database record pointing at a registered handler; a
genuinely new kind of analysis is a new handler.
"""
