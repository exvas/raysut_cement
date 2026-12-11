# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Days the employee came in after the shift start."""

from raysut_cement.raysut_cement.report.attendance_exceptions import run


def execute(filters=None):
	return run("late", filters)
