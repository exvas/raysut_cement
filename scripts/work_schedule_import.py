"""Apply the SuccessFactors work schedule (weekly off per employee) to a site over the REST API.

	RC_TOKEN=api_key:api_secret python3 scripts/work_schedule_import.py SITE WORKBOOK

WORKBOOK: Raysutcemployees_Workschedule.xlsx (Employee ID, First/Middle/Last Name, Work Schedule).
R1P1 is the company's week (Friday + Saturday off), so those employees stay on the company's lists;
every other schedule gets its own "<name> <year>" holiday lists, assigned per employee. Safe to run
again; an employee whose schedule changed moves to the new lists.
"""

import argparse
from collections import defaultdict

from tams_import import batches, call

YEARS = [2026, 2027]
# the schedule's code (before the first "-") -> (holiday list name, weekly off); None = company lists
SCHEDULES = {
	"R1P1": None,
	"6_7 DaysWS": ("Raysut 6-7 Day Week", []),  # no fixed weekly off: the roster sets it
	"S_S": ("Raysut Off Sat-Sun", ["Saturday", "Sunday"]),
	"T_F": ("Raysut Off Thu-Fri", ["Thursday", "Friday"]),
	"S_M": ("Raysut Off Sun-Mon", ["Sunday", "Monday"]),
	"T_W": ("Raysut Off Tue-Wed", ["Tuesday", "Wednesday"]),
	"W_T": ("Raysut Off Wed-Thu", ["Wednesday", "Thursday"]),
	"M_T": ("Raysut Off Mon-Tue", ["Monday", "Tuesday"]),
}


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("site")
	parser.add_argument("workbook")
	args = parser.parse_args()

	from openpyxl import load_workbook

	sheet = load_workbook(args.workbook, read_only=True, data_only=True).worksheets[0]
	header, *rows = [r for r in sheet.iter_rows(values_only=True) if any(v not in (None, "") for v in r)]
	col = {str(h).strip(): i for i, h in enumerate(header)}

	groups, unknown = defaultdict(list), []
	for r in rows:
		number, schedule = r[col["Employee ID"]], str(r[col["Work Schedule"]] or "").strip()
		if number is None:
			continue
		number = str(int(number)) if isinstance(number, float) else str(number).strip()
		code = schedule.split("-")[0].strip()
		if code not in SCHEDULES:
			unknown.append(f"{number}: {schedule}")
			continue
		groups[code].append(number)

	for code, numbers in groups.items():
		target = SCHEDULES[code]
		done, errors = 0, []
		for batch in batches(numbers, 20):
			result = call(args.site, "group_company.assign_employee_holiday_lists", employee_numbers=batch,
						  prefix=target[0] if target else None, weekly_off=target[1] if target else [], years=YEARS)
			done += len(batch) - len(result["errors"])
			errors += result["errors"]
		print(f"{code}: {done} employees on {target[0] if target else 'the company lists (Fri + Sat)'}", flush=True)
		for error in errors:
			print("  error:", error)
	for line in unknown:
		print("  unknown schedule:", line)


if __name__ == "__main__":
	main()
