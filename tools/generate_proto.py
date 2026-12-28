import argparse
import subprocess
import sys
from pathlib import Path

import grpc_tools

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cpp-out", type=Path)
    args = parser.parse_args()
    includes = [
        f"-I{ROOT / 'proto'}",
        f"-I{Path(grpc_tools.__file__).parent / '_proto'}",
    ]
    schema = str(ROOT / "proto" / "redbot" / "v1" / "robot.proto")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "grpc_tools.protoc",
            *includes,
            f"--python_out={ROOT / 'host' / 'src'}",
            f"--pyi_out={ROOT / 'host' / 'src'}",
            schema,
        ],
        check=True,
    )
    if args.cpp_out is not None:
        args.cpp_out.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["protoc", includes[0], f"--cpp_out={args.cpp_out.resolve()}", schema],
            check=True,
        )


if __name__ == "__main__":
    main()
