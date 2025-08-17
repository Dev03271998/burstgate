"""The fixed layout of a rendered pack. Shared by the renderer and the gate."""

SUMMARY_SHEET = "Summary"
DATA_SHEET = "Data"

DATA_HEADERS = ("store_code", "region", "iso_week", "line_item", "actual", "budget", "prior_year")
DATA_FIRST_ROW = 2

SUMMARY_HEADERS = ("Store", "Region", "Actual", "Budget", "Prior year", "Variance vs budget")
SUMMARY_WEEK_CELL = "B2"
SUMMARY_PERIOD_CELL = "B3"
SUMMARY_HEADER_ROW = 5
SUMMARY_FIRST_ROW = 6
TOTAL_LABEL = "Total"

# Data columns holding the three measures, and the Summary columns that sum them.
MEASURE_DATA_COLUMNS = ("E", "F", "G")
MEASURE_SUMMARY_COLUMNS = ("C", "D", "E")
