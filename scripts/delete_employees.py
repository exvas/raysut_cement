"""Permanently delete the employees in a workbook (ERPNext ID, Employee Number, ...) and everything
recorded against them, over the REST API. Take a full site backup first: this cannot be undone.

	RC_TOKEN=api_key:api_secret python3 scripts/delete_employees.py SITE WORKBOOK [--company NAME] [--yes]

Without --yes it only counts what would go. Rows whose ID and number don't match, from another
company, or with a user login are skipped and listed.
"""

import argparse

from tams_import import batches, call


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("site")
	parser.add_argument("workbook")
	parser.add_argument("--company", default="Raysut Cement Company SAOG")
	parser.add_argument("--yes", action="store_true", help="really delete (without it: a dry run)")
	args = parser.parse_args()

	from openpyxl import load_workbook

	sheet = load_workbook(args.workbook, read_only=True, data_only=True).worksheets[0]
	header, *rows = [r for r in sheet.iter_rows(values_only=True) if any(v not in (None, "") for v in r)]
	col = {str(h).strip(): i for i, h in enumerate(header)}
	pairs = [[str(r[col["ERPNext ID"]]).strip(), str(r[col["Employee Number"]]).strip()] for r in rows if r[col["ERPNext ID"]]]

	print(f"{len(pairs)} employees in the file; {'DELETING' if args.yes else 'dry run, nothing is deleted'}")
	employees, records, skipped = 0, {}, []
	for i, batch in enumerate(batches(pairs, 10)):
		result = call(args.site, "cleanup.delete_employees", pairs=batch, company=args.company, confirm=int(args.yes))
		employees += result["employees"]
		skipped += result["skipped"]
		for doctype, n in result["records"].items():
			records[doctype] = records.get(doctype, 0) + n
		print(f"  {min((i + 1) * 10, len(pairs))}/{len(pairs)}: {employees} employees", flush=True)
	print(("deleted" if args.yes else "would delete"), employees, "employees and:")
	for doctype, n in sorted(records.items()):
		print(f"  {doctype}: {n}")
	for line in skipped:
		print("  skipped:", line)


if __name__ == "__main__":
	main()
