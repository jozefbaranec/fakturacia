import subprocess
import sys
from pathlib import Path
from textwrap import dedent


def test_first_validation_in_worker_exits_cleanly():
    process = subprocess.run(
        [sys.executable, "-c", dedent('''
            from concurrent.futures import ThreadPoolExecutor
            from threading import Barrier

            from app.validate import validate

            xml = b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"/>'
            ready = Barrier(3)

            def validate_in_worker():
                ready.wait(timeout=10)
                return validate(xml)

            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(validate, xml).result()

            assert {issue.layer for issue in first.errors} == {"XSD", "EN 16931", "Peppol"}
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = [pool.submit(validate_in_worker) for _ in range(3)]
                assert all(future.result() == first for future in futures)

            print("validation_completed", flush=True)
        ''')],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert process.returncode == 0, f"{process.stdout}\n{process.stderr[:2000]}"
    assert process.stdout.strip() == "validation_completed"


def test_missing_peppol_rules_are_reported():
    # A separate process: Saxon must not be released outside its worker thread.
    process = subprocess.run(
        [sys.executable, "-c", dedent('''
            from pathlib import Path

            from app import validate

            validate.SCHEMATRONS[1] = ("Peppol", Path("missing.xslt"))
            result = validate.validate(b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"/>')
            assert {issue.layer for issue in result.errors} == {"XSD", "EN 16931"}
            warning, = [issue for issue in result.warnings if issue.layer == "Peppol"]
            assert "update_rules.py --peppol" in warning.message
            print("validation_completed", flush=True)
        ''')],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert process.returncode == 0, f"{process.stdout}\n{process.stderr[:2000]}"
    assert process.stdout.strip() == "validation_completed"


def test_missing_en16931_rules_are_not_reported_as_valid():
    process = subprocess.run(
        [sys.executable, "-c", dedent('''
            from pathlib import Path

            from app import validate

            validate.SCHEMATRONS[0] = ("EN 16931", Path("missing.xslt"))
            try:
                validate.validate(b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"/>')
            except validate.MissingRulesError as e:
                assert "Kontrola neúplná" in str(e) and "update_rules.py" in str(e)
                print("incomplete_reported", flush=True)
        ''')],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert process.returncode == 0, f"{process.stdout}\n{process.stderr[:2000]}"
    assert process.stdout.strip() == "incomplete_reported"
