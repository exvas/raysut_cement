# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Days marked Absent, plus working days with no attendance at all."""

from raysut_cement.raysut_cement.report.attendance_exceptions import run


def execute(filters=None):
	return run("absent", filters)
