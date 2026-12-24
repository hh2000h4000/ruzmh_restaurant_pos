# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Signing a bill in half the time (`D-447`).

`ksa_compliance` starts a Java program for every invoice, and the customer waits
for it: nearly all of a payment's seconds, where everything of ours takes under
one. Java prepares itself for hours of work and is gone in seconds, so it is
told to be quick instead:

* **The light compiler and collector** (`QUICK`): half the processor work.
* **A class archive**: the same five thousand classes are read out of the jars
  and checked for every bill. Java can keep them ready in one file, made once
  from a real signing.

**Neither can stop a sale.** An archive that is missing, damaged or of another
version is ignored by Java, which then starts as it always did.

The options travel in `ZATCA_CLI_OPTS`, which the tool's own launcher reads:
nothing of theirs is changed.
"""

import hashlib
import os
import subprocess
import tempfile

import frappe

from restaurant_pos.utils.zatca import RECORD

OPTIONS = "ZATCA_CLI_OPTS"

#: The last one keeps Java's own warnings out of the answer, which is read as JSON.
QUICK = "-XX:TieredStopAtLevel=1 -XX:+UseSerialGC -XX:+DisplayVMOutputToStderr"


def hurry(settings) -> None:
	"""Set for whatever this process signs next."""
	archive = archive_path(settings)
	os.environ[OPTIONS] = f"{QUICK} -XX:SharedArchiveFile={archive}" if os.path.exists(archive) else QUICK


def archive_path(settings) -> str:
	"""One per tool and Java: an upgrade of either asks for a new one."""
	tool = hashlib.sha256(f"{settings.zatca_cli_path}|{settings.java_home}".encode()).hexdigest()[:12]
	return os.path.abspath(frappe.get_site_path(f"rpos-zatca-{tool}.jsa"))


def build_archives() -> None:
	"""Daily: a company that has signed a bill and has no archive yet gets one."""
	if not frappe.db.table_exists(RECORD):
		return
	for name in frappe.get_all("ZATCA Business Settings", filters={"status": "Active"}, pluck="name"):
		settings = frappe.get_doc("ZATCA Business Settings", name)
		if settings.zatca_cli_path and not os.path.exists(archive_path(settings)):
			_build(settings)


def _build(settings) -> None:
	"""Sign the last bill again, into a folder thrown away, to learn what Java loads.

	Nothing is recorded, counted or sent.
	"""
	signed = frappe.get_all(
		RECORD,
		filters={"invoice_xml": ("is", "set")},
		pluck="invoice_xml",
		order_by="creation desc",
		limit=1,
	)
	if not signed:
		return

	archive = archive_path(settings)
	with tempfile.TemporaryDirectory() as folder:
		invoice, classes = os.path.join(folder, "invoice.xml"), os.path.join(folder, "classes")
		with open(invoice, "w", encoding="utf-8") as file:
			file.write(signed[0])
		tool = settings.zatca_cli_path
		command = [tool, "sign", "-b", os.path.dirname(os.path.dirname(tool))]
		command += ["-o", os.path.join(folder, "signed.xml")]
		command += ["-c", settings.cert_path, "-k", settings.private_key_path, invoice]

		# Written beside its place and moved there: a payment never meets half a file.
		unfinished = f"{archive}.new"
		done = _run(command, settings, f"-Xshare:off -XX:DumpLoadedClassList={classes}") and _run(
			command,
			settings,
			f"-Xshare:dump -XX:SharedClassListFile={classes} -XX:SharedArchiveFile={unfinished}",
		)
	if done and os.path.exists(unfinished):
		os.replace(unfinished, archive)


def _run(command: list[str], settings, options: str) -> bool:
	env = {**os.environ, OPTIONS: f"{QUICK} {options}"}
	if settings.java_home:
		env["JAVA_HOME"] = settings.java_home
	try:
		return subprocess.run(command, capture_output=True, env=env, timeout=120).returncode == 0
	except (OSError, subprocess.TimeoutExpired):
		return False
