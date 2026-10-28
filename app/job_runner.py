"""Disposable computation process: terminating it cannot leave a DB transaction."""
import json
from pathlib import Path
import sys
import traceback

from .jobs import execute
from .solver.models import SolveError


def main():
    source, destination = map(Path,sys.argv[1:])
    try:
        job = json.loads(source.read_text())
        result,artifacts = execute(job["model"],job["snapshot"])
        payload = {"state":"succeeded","result":result,"artifacts":artifacts}
    except SolveError as exc:
        payload = {"state":exc.status,"error":str(exc)}
    except Exception as exc:
        traceback.print_exc()
        payload = {"state":"failed","error":f"{type(exc).__name__}: {exc}"}
    destination.write_text(json.dumps(payload,allow_nan=False))


if __name__ == "__main__":
    main()
