"""Private worker entry point; no model import before runtime isolation."""
import importlib.util
import sys
from pathlib import Path

from .profile import RuntimeProfile
from .records import read_record


class RedactedStream:
    def __init__(self, stream, secret):
        self.stream = stream
        self.secret = secret.decode() if isinstance(secret, bytes) else secret
    def write(self, value):
        return self.stream.write(value.replace(self.secret, "[REDACTED]") if self.secret else value)
    def flush(self):
        return self.stream.flush()
    def __getattr__(self, name):
        return getattr(self.stream, name)


def main():
    path, record_path, action = sys.argv[1:]
    profile = RuntimeProfile.load(path)
    record = read_record(record_path)
    profile.activate(profile.path("scratch_root") / record["run_id"])
    if action == "run":
        # Import the existing external module at runtime; never copy or hash it.
        spec = importlib.util.spec_from_file_location("private_keys", profile.path("premise_key_file"))
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        sys.modules["private_keys"] = module
        sys.stdout = RedactedStream(sys.stdout, module.KEY_PREMISE)
        sys.stderr = RedactedStream(sys.stderr, module.KEY_PREMISE)
    from .runner import inventory_job, model_job
    if action == "inventory":
        inventory_job(profile, Path(record_path))
    elif action == "run":
        model_job(profile, Path(record_path))
    else:
        raise ValueError("Unknown worker action.")


if __name__ == "__main__":
    main()
