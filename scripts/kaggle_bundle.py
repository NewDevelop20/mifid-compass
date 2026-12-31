"""Prepare the two folders that the Kaggle CLI uploads for an offline benchmark run.

    python scripts/kaggle_bundle.py data/offline/requests_<model>_dev.jsonl \
        --user KAGGLE_USER --model Qwen/Qwen3.5-9B --revision COMMIT --name qwen-v2
    kaggle datasets create -p data/offline/kaggle/qwen-v2/dataset      # private unless --public
    kaggle kernels push -p data/offline/kaggle/qwen-v2/kernel          # runs on two T4
    kaggle kernels status KAGGLE_USER/mifid-run-qwen-v2
    kaggle kernels output KAGGLE_USER/mifid-run-qwen-v2 -p data/offline/kaggle/qwen-v2/output

Each `--name` (model and prompt) has its own dataset and kernel, so two runs can overlap.
The dataset holds the prompts and `generate_offline.py`; the kernel only installs the
libraries and runs that script. Both are private: the prompts quote texts that cannot be
redistributed. For the repair turns, run this again and use `kaggle datasets version`.
"""

import argparse
import json
import shutil
from pathlib import Path

TRANSFORMERS = "5.27.1"  # the version whose chunked prefill was checked against a full one
RUNNER = '''"""Answer the prompts of the attached private dataset (see scripts/kaggle_bundle.py)."""

import subprocess
import sys
from pathlib import Path

script = next(Path("/kaggle/input").rglob("generate_offline.py"))
subprocess.run(
    [sys.executable, "-m", "pip", "install", "-q", "-U", "transformers=={transformers}",
     "accelerate"],
    check=True,
)
subprocess.run(
    [sys.executable, "-u", str(script), str(script.with_name("requests.jsonl")),
     "/kaggle/working/responses.jsonl", "--model", {model!r}, "--revision", {revision!r},
     "--prefill-chunk-size", "{prefill_chunk_size}"],
    check=True,
)
'''


def bundle(
    requests: Path,
    user: str,
    model: str,
    revision: str,
    name: str,
    out: Path,
    prefill_chunk_size: int = 1024,
) -> tuple[Path, Path]:
    """Write the dataset and kernel folders under `out / name`, and return them."""
    dataset, kernel = out / name / "dataset", out / name / "kernel"
    dataset_id = f"{user}/mifid-prompts-{name}"
    for folder in (dataset, kernel):
        folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(requests, dataset / "requests.jsonl")
    shutil.copyfile(
        Path(__file__).with_name("generate_offline.py"), dataset / "generate_offline.py"
    )
    dataset_meta = {
        "title": f"mifid prompts {name}",
        "id": dataset_id,
        "licenses": [{"name": "unknown"}],
    }
    kernel_meta = {
        "id": f"{user}/mifid-run-{name}",
        "title": f"mifid run {name}",
        "code_file": "run.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": "true",
        "enable_gpu": "true",
        "enable_internet": "true",
        "machine_shape": "NvidiaTeslaT4",
        "dataset_sources": [dataset_id],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    (dataset / "dataset-metadata.json").write_text(json.dumps(dataset_meta, indent=2), "utf-8")
    (kernel / "kernel-metadata.json").write_text(json.dumps(kernel_meta, indent=2), "utf-8")
    (kernel / "run.py").write_text(
        RUNNER.format(
            model=model,
            revision=revision,
            transformers=TRANSFORMERS,
            prefill_chunk_size=prefill_chunk_size,
        ),
        "utf-8",
    )
    return dataset, kernel


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("requests", type=Path)
    parser.add_argument("--user", required=True, help="Kaggle user name")
    parser.add_argument("--model", required=True)
    parser.add_argument("--revision", required=True, help="commit of the model repository")
    parser.add_argument("--name", required=True, help="slug of the run, e.g. qwen-v2")
    parser.add_argument("--out", type=Path, default=Path("data/offline/kaggle"))
    parser.add_argument("--prefill-chunk-size", type=int, default=1024, help="256 for a 12B model")
    args = parser.parse_args()
    folders = bundle(
        args.requests,
        args.user,
        args.model,
        args.revision,
        args.name,
        args.out,
        args.prefill_chunk_size,
    )
    for folder in folders:
        print(folder)


if __name__ == "__main__":
    main()
