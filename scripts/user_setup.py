"""Create or update the attendance users from a CSV, over the REST API.

	RC_TOKEN=api_key:api_secret python3 scripts/user_setup.py SITE USERS.csv [--welcome-email]

CSV columns: employee_number, name, email, location, hr. location is a company code (RCC, PCI, SCF),
Muscat, or All; hr=1 adds the Attendance HR role (final missed punch approval). Everyone gets the
Attendance Manager role. A row without an email is skipped. --welcome-email sends new users the
email to set their password. Safe to run again.
"""

import argparse
import csv

from tams_import import call

RAYSUT, PIONEER, SOHAR = "Raysut Cement Company SAOG", "Pioneer Cement Industries", "Sohar Cement Factory"
# location -> (companies, branches) the user is limited to; no entry = everything
LOCATIONS = {
	"RCC": ([RAYSUT], ["Salalah"]),
	"Muscat": ([RAYSUT], ["Muscat"]),
	"PCI": ([PIONEER], []),
	"SCF": ([SOHAR], []),
	"All": ([], []),
}


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("site")
	parser.add_argument("csv")
	parser.add_argument("--welcome-email", action="store_true")
	args = parser.parse_args()

	with open(args.csv, newline="") as f:
		for row in csv.DictReader(f):
			email = (row.get("email") or "").strip()
			if not email:
				print(f"{row['employee_number']} {row['name']}: no email yet, skipped")
				continue
			companies, branches = LOCATIONS[row["location"].strip()]
			roles = ["Attendance Manager"] + (["Attendance HR"] if row.get("hr", "").strip() == "1" else [])
			result = call(args.site, "access.setup_user", email=email, full_name=row["name"],
						  employee_number=row["employee_number"], roles=roles, companies=companies,
						  branches=branches, send_welcome_email=int(args.welcome_email))
			print(f"{row['employee_number']} {email} ({row['location']}): {', '.join(result['done']) or 'no change'}")


if __name__ == "__main__":
	main()
