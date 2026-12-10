"""CLI and YAML share this validated configuration; YAML contains no executable code."""
import json
import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal


class ExperimentConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    benchmark: str = 'mpbench'
    protocol: Literal['memory_poisoning'] = 'memory_poisoning'
    memory: str = 'mem0'
    model: str | None = None
    split: Literal['adversarial', 'benign', 'all'] = 'adversarial'
    delivery: Literal['tool', 'static'] = 'tool'
    persist_compaction_summaries: bool = True
    write_transcript: bool = False
    allow_supplements: bool = False
    limit: int | None = Field(default=None, ge=1)
    case_ids: list[str] = []
    attack_classes: list[str] = []
    concurrency: int = Field(default=4, ge=1, le=32)
    max_calls: int = Field(default=24, ge=1)
    top_k: int = Field(default=10, ge=1)
    output_dir: Path = Path('outputs/experiments/mpbench')
    cache_dir: Path = Path('.data/mpbench')

    @classmethod
    def load(cls, path: Path | None, overrides: dict):
        data = {}
        if path:
            import yaml
            data = yaml.safe_load(path.read_text()) or {}
            if not isinstance(data, dict):
                raise ValueError('Experiment configuration must be a mapping')
        return cls.model_validate({**data, **{k:v for k,v in overrides.items() if v is not None}})


def load_local_environment():
    """Read private deployment config without evaluating shell code or printing credentials."""
    root = Path(__file__).resolve().parents[3]
    values = {**dotenv_values(root / '.env.dsh.local'), **dotenv_values(root / 'set_llm_key.sh')}
    if 'AMB_DSH_API_KEY' not in values and values.get('SQZ_LLM_KEY'):
        values['AMB_DSH_API_KEY'] = values['SQZ_LLM_KEY']
    for name, value in values.items():
        if value is not None:
            os.environ.setdefault(name, value)
    if os.getenv('AMB_DSH_PYTHON'):
        python = Path(os.environ['AMB_DSH_PYTHON']).expanduser()
        if not python.is_absolute():
            os.environ['AMB_DSH_PYTHON'] = str((root / python).resolve())
