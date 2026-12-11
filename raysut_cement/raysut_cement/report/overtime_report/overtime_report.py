# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""OT1 (normal days) and OT2 (off days and holidays) per day or per employee."""

from raysut_cement.raysut_cement.report.attendance_exceptions import run


def execute(filters=None):
	return run("overtime", filters)
