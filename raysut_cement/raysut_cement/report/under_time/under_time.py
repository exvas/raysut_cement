# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Under time: the days an employee worked less than the shift's required hours (Day-wise), or
the days and the total shortfall per employee (Summary, the default)."""

from raysut_cement.raysut_cement.report.attendance_exceptions import run


def execute(filters=None):
	filters = dict(filters or {})
	filters.setdefault("view", "Summary")
	return run("under_time", filters)
