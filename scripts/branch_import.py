"""Set employees' Branch (work location) from a site list, over the REST API.

	RC_TOKEN=api_key:api_secret python3 scripts/branch_import.py SITE WORKBOOK BRANCH [--others BRANCH] [--company NAME]

WORKBOOK: a list such as MUSCAT_Employee_list.XLSX (Employee No, ..., Grade). Everyone in it gets
BRANCH (and their Grade); with --others, every other employee of the company gets that branch.
Safe to run again.
"""

import argparse

from tams_import import call


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("site")
	parser.add_argument("workbook")
	parser.add_argument("branch")
	parser.add_argument("--others", help="branch for everyone else in the company")
	parser.add_argument("--company", default="Raysut Cement Company SAOG")
	args = parser.parse_args()

	from openpyxl import load_workbook

	sheet = load_workbook(args.workbook, read_only=True, data_only=True).worksheets[0]
	header, *rows = [r for r in sheet.iter_rows(values_only=True) if any(v not in (None, "") for v in r)]
	col = {str(h).strip(): i for i, h in enumerate(header)}
	people = [[str(r[col["Employee No"]]).strip(), args.branch, str(r[col["Grade"]] or "") if "Grade" in col else ""]
			  for r in rows if r[col["Employee No"]]]

	# one call: the list's people, then everyone else in the company (a site list is short)
	result = call(args.site, "group_company.set_branches", company=args.company, rows=people, others=args.others)
	for error in result["errors"]:
		print("  error:", error)
	print(f"{args.branch}: {result['updated']} employees; {args.others or 'others'}: {result['others']} changed")

if __name__ == "__main__":
	main()
