# In bench IPython console:  %run press/scripts/cleanup_cname_records.py
# Runs the daily CNAME cleanup (cleanup_cname_records) for one Root Domain at a time.
# Prints what it deletes, by reason. Set DRY_RUN = False to delete.
# Deletes at most LIMIT records per domain in one run. Run it again for the next batch.
from collections import Counter

import frappe

from press.press.doctype.root_domain.root_domain import RootDomain

DRY_RUN = True
LIMIT = 100
SHOW = 5  # records printed for each reason

# No functions or comprehensions: pasted into bench console, they can't see top-level names
for name in frappe.get_all("Root Domain", {"dns_provider": "AWS Route 53"}, pluck="name"):
	if input(f"{name}: check? [y/N] ") != "y":
		continue
	domain = RootDomain("Root Domain", name)
	zone = domain.own_hosted_zone
	if not zone:
		print(name, "SKIPPED: no hosted zone of its own")
		continue
	counts: Counter = Counter()
	deleted = 0
	for page in domain.get_unused_cname_records(zone):
		batch: list[dict] = []
		for record, reason in page:
			counts[reason] += 1
			if counts[reason] <= SHOW:
				print(" ", reason, record["Name"], "->", record["ResourceRecords"][0]["Value"])
			if deleted + len(batch) < LIMIT:
				batch.append(record)
		if batch and not DRY_RUN:
			domain.delete_dns_records(zone, batch)
		deleted += len(batch)
	print(name, "found:", dict(counts), "| deleted:" if not DRY_RUN else "| would delete:", deleted)
