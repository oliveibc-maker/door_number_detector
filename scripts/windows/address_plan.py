"""Run the address-lookup plan on 402 in one go (docs/agents/address-lookup-plan.md).

1. Finds the SQL Server that holds GEO_DB if SRC_DB_SERVER is unset: local SQL Server
   instances, ODBC data sources, and SSMS / Azure Data Studio connection history.
   Each candidate is tried with the configured driver and Windows login, using one
   bounded `SELECT TOP (1)`. The server found is added to .env (after a backup).
2. Builds the dev/holdout workbooks with the bounded N3 extract, unless they exist.
3. Runs the address lookup on the 17-row and the larger dev workbook.
4. Only if you type "yes": the paid aimed capture (preview shown first) and its
   evaluation.

Everything is written to RESULTS (counts only). Server names are never printed.
Run from the repository with the application's Python:
    %USERPROFILE%\\py311\\python.exe scripts\\windows\\address_plan.py
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from door_number_detector.core.config import Config
from door_number_detector.core.sources.sqlserver import connect_sqlserver

PROBE = "SELECT TOP (1) 1 FROM [GEO_DB].[SGM].[SGM_PORTA]"


def _registry_candidates():
    try:
        import winreg
    except ImportError:
        return []
    found = []

    def values(root, path):
        try:
            with winreg.OpenKey(root, path) as key:
                index = 0
                while True:
                    try:
                        yield winreg.EnumValue(key, index)
                    except OSError:
                        return
                    index += 1
        except OSError:
            return

    def subkeys(root, path):
        try:
            with winreg.OpenKey(root, path) as key:
                index = 0
                while True:
                    try:
                        yield winreg.EnumKey(key, index)
                    except OSError:
                        return
                    index += 1
        except OSError:
            return

    machine = winreg.HKEY_LOCAL_MACHINE
    for name, _, _ in values(
        machine, r"SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL"
    ):
        found.append("localhost" if name.upper() == "MSSQLSERVER" else f"localhost\\{name}")
    for root in (winreg.HKEY_CURRENT_USER, machine):
        for base in (r"SOFTWARE\ODBC\ODBC.INI", r"SOFTWARE\WOW6432Node\ODBC\ODBC.INI"):
            for dsn in subkeys(root, base):
                settings = {
                    name.lower(): value for name, value, _ in values(root, rf"{base}\{dsn}")
                }
                server = settings.get("server")
                if isinstance(server, str) and server.strip():
                    # Data sources that name GEO_DB go first.
                    if str(settings.get("database", "")).upper() == "GEO_DB":
                        found.insert(0, server.strip())
                    else:
                        found.append(server.strip())
    return found


def _history_candidates():
    found = []
    appdata = Path(os.environ.get("APPDATA", ""))
    if not appdata.is_dir():
        return found
    for path in appdata.glob("Microsoft/SQL Server Management Studio/*/UserSettings.xml"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        found += re.findall(r"<(?:Instance|ServerName)>([^<]{1,200})</", text)
    settings = appdata / "azuredatastudio" / "User" / "settings.json"
    if settings.is_file():
        try:
            text = settings.read_text(encoding="utf-8", errors="ignore")
            found += re.findall(r'"server"\s*:\s*"([^"]{1,200})"', text)
        except OSError:
            pass
    return found


def candidate_servers():
    seen, ordered = set(), []
    for server in _registry_candidates() + _history_candidates():
        key = server.strip().lower()
        if key and key not in seen:
            seen.add(key)
            ordered.append(server.strip())
    return ordered


def works(server):
    os.environ["SRC_DB_SERVER"] = server
    try:
        connection = connect_sqlserver(Config(), timeout=5)
    except Exception as exc:
        return f"{type(exc).__name__} {exc.args[0] if exc.args else ''}".strip()
    try:
        connection.cursor().execute(PROBE).fetchone()
        return None
    except Exception as exc:
        return f"{type(exc).__name__} {exc.args[0] if exc.args else ''}".strip()
    finally:
        connection.close()


def find_server(results):
    configured = os.environ.get("SRC_DB_SERVER", "").strip()
    if configured:
        error = works(configured)
        results["database"] = {"source": "configured", "connected": error is None, "error": error}
        return configured if error is None else None
    candidates = candidate_servers()
    attempts = []
    for index, server in enumerate(candidates, start=1):
        error = works(server)
        attempts.append({"candidate": index, "error": error})
        print(
            f"database candidate {index}/{len(candidates)}: {'connected' if error is None else error}"
        )
        if error is None:
            results["database"] = {
                "source": "discovered",
                "candidates": len(candidates),
                "attempts": attempts,
            }
            return server
    os.environ.pop("SRC_DB_SERVER", None)
    results["database"] = {
        "source": "not_found",
        "candidates": len(candidates),
        "attempts": attempts,
    }
    return None


def save_server(env_file, server):
    # surrogateescape keeps any non-UTF-8 bytes in .env unchanged on write.
    text = (
        env_file.read_text(encoding="utf-8", errors="surrogateescape") if env_file.exists() else ""
    )
    if re.search(r"^SRC_DB_SERVER=.+", text, flags=re.MULTILINE):
        return
    backup = env_file.with_name(".env.before-address-plan")
    if env_file.exists() and not backup.exists():
        backup.write_text(text, encoding="utf-8", errors="surrogateescape")
    text = re.sub(r"^SRC_DB_SERVER=[ \t]*\r?\n?", "", text, flags=re.MULTILINE)
    if text and not text.endswith("\n"):
        text += "\n"
    env_file.write_text(
        text + f"SRC_DB_SERVER={server}\n", encoding="utf-8", errors="surrogateescape"
    )


def run(results, name, *arguments):
    print(f"\n== {name}", flush=True)
    completed = subprocess.run(
        [sys.executable, "-m", *arguments], capture_output=True, text=True, env=os.environ.copy()
    )
    output = completed.stdout.strip()
    try:
        value = json.loads(output)
    except ValueError:
        value = {"exit_code": completed.returncode, "error": completed.stderr.strip()[-600:]}
    results[name] = value
    print(json.dumps(value, indent=2) if completed.returncode == 0 else value)
    return completed.returncode == 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eval-dir", type=Path, default=Path(r"C:\dnd\eval"))
    parser.add_argument("--data-dir", type=Path, default=Path(r"C:\dnd\data"))
    parser.add_argument(
        "--results", type=Path, default=Path(r"C:\dnd\eval\address-plan-results.json")
    )
    args = parser.parse_args(argv)
    Config()  # loads .env from the current directory without overriding the environment
    address_db = args.data_dir / "address" / "ine-pt-2023.sqlite"
    dev_capture = args.data_dir / "eval" / "dev-capture" / "manifest.json"
    aimed = args.data_dir / "eval" / "aimed-capture"
    n3 = args.eval_dir / "n3"
    results = {}

    def save():
        args.results.write_text(json.dumps(results, indent=2), encoding="utf-8")

    for required in (address_db, args.eval_dir / "dev.xlsx", dev_capture):
        if not required.exists():
            sys.exit(f"missing {required}")

    run(
        results,
        "lookup_dev17",
        "door_number_detector.core.lookup_eval",
        str(args.eval_dir / "dev.xlsx"),
        "--address-db",
        str(address_db),
    )
    save()

    if not (n3 / "dev.xlsx").exists():
        server = find_server(results)
        save()
        if server is not None:
            save_server(Path(".env"), server)
            run(
                results,
                "extract_n3",
                "door_number_detector.core.eval_extract",
                "--base-dev",
                str(args.eval_dir / "dev.xlsx"),
                "--auto-streets",
                "--output-dir",
                str(n3),
                "--confirm-query",
            )
            save()
        else:
            print("\nNo reachable GEO_DB server found; skipping the larger lookup.")
    if (n3 / "dev.xlsx").exists():
        run(
            results,
            "lookup_n3_dev",
            "door_number_detector.core.lookup_eval",
            str(n3 / "dev.xlsx"),
            "--address-db",
            str(address_db),
        )
        save()

    if not (aimed / "manifest.json").exists():
        run(
            results,
            "aimed_capture_preview",
            "door_number_detector.core.grid_capture",
            str(dev_capture),
            "--output",
            str(aimed),
            "--aim-addresses",
            str(address_db),
            "--max-images-per-case",
            "24",
        )
        save()
        cost = results["aimed_capture_preview"].get("max_image_cost_eur")
        prompt = f"\nRun the paid aimed capture now (at most EUR {cost})? Type yes to spend: "
        if cost is not None and input(prompt).strip().lower() == "yes":
            run(
                results,
                "aimed_capture",
                "door_number_detector.core.grid_capture",
                str(dev_capture),
                "--output",
                str(aimed),
                "--aim-addresses",
                str(address_db),
                "--max-images-per-case",
                "24",
                "--confirm-spend",
            )
            save()
    if (aimed / "manifest.json").exists():
        run(
            results,
            "aimed_ocr_eval",
            "door_number_detector.core.ocr_eval",
            str(aimed / "manifest.json"),
            "--allow-image-files",
            "--summary-only",
        )
        run(
            results,
            "aimed_candidate_eval",
            "door_number_detector.core.candidate_eval",
            str(aimed / "manifest.json"),
            "--address-db",
            str(address_db),
            "--rerun-ocr",
            "--allow-image-files",
        )
        save()

    print(f"\nDone. Paste the contents of {args.results}")


if __name__ == "__main__":
    main()
