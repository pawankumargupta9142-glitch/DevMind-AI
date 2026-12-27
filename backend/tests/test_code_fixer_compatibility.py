import asyncio
import importlib
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.schemas.repository_analysis import AnalysisFinding
from app.services.code_fixer import CodeFixer, _build_messages


_SUGGESTED_PROCESSOR = """from datetime import datetime, timezone
import math

from backend.core.anomaly_detector import AnomalyDetector
from backend.core.memory_manager import MemoryManager
from backend.stream.data_generator import generate_data


class StreamProcessor:
    def __init__(self):
        self.detector = AnomalyDetector()
        self.memory = MemoryManager()

    def process(self, value=None):
        if value is None:
            data = generate_data()
        elif isinstance(value, dict):
            data = value
        else:
            data = {"cpu": value}

        if not isinstance(data, dict) or data.get("cpu") is None:
            raise ValueError("Stream data must contain a cpu value")

        if isinstance(data["cpu"], bool):
            raise ValueError("Stream cpu value must be finite and numeric")
        try:
            current_cpu = float(data["cpu"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Stream cpu value must be numeric") from exc
        if not math.isfinite(current_cpu):
            raise ValueError("Stream cpu value must be finite and numeric")

        def optional_metric(name):
            metric = data.get(name)
            if metric is None or isinstance(metric, bool):
                return None
            try:
                metric = float(metric)
            except (TypeError, ValueError):
                return None
            return metric if math.isfinite(metric) else None

        ram = optional_metric("ram")
        network = optional_metric("network")

        history = self.memory.get_data()
        past_cpu_values = [
            float(record["cpu"])
            for record in history
            if (
                isinstance(record, dict)
                and record.get("cpu") is not None
                and not isinstance(record.get("cpu"), bool)
                and math.isfinite(float(record["cpu"]))
            )
        ]
        is_anomaly, anomaly_score = self.detector.detect(
            past_cpu_values,
            current_cpu,
        )

        result = {
            "cpu": current_cpu,
            "ram": ram,
            "network": network,
            "anomaly": bool(is_anomaly),
            "anomaly_score": float(anomaly_score),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self.memory.add_data(result)
        return result

    def recent(self, limit=60):
        records = self.memory.get_data()
        if limit is None:
            return records
        if limit <= 0:
            return []
        return records[-limit:]
"""

_ANOMALY_DETECTOR_SOURCE = """class AnomalyDetector:
    def __init__(self):
        self.calls = []

    def detect(self, values, current_value):
        self.calls.append((list(values), current_value))
        return current_value >= 90, round(current_value / 10, 2)
"""

_MEMORY_MANAGER_SOURCE = """from collections import deque

class MemoryManager:
    def __init__(self, window_size=100):
        self.window = deque(maxlen=window_size)

    def add_data(self, data):
        self.window.append(data)

    def get_data(self):
        return list(self.window)
"""

_DATA_GENERATOR_SOURCE = """GENERATED = []

def generate_data():
    data = {"cpu": 51.25, "ram": 62.5, "network": 12.75}
    GENERATED.append(data)
    return data
"""


class _MockAIService:
    def __init__(self, suggested_code: str) -> None:
        self.response = json.dumps(
            {
                "suggested_code": suggested_code,
                "explanation": "Preserve the stream processor contracts.",
            }
        )
        self.messages: list[list[dict[str, str]]] = []

    def request_size_bytes(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict[str, Any] | None = None,
        max_completion_tokens: int | None = None,
    ) -> int:
        return len(
            json.dumps(
                {
                    "messages": messages,
                    "response_format": response_format,
                    "max_completion_tokens": max_completion_tokens,
                },
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_request_bytes: int | None = None,
        response_format: dict[str, Any] | None = None,
        max_completion_tokens: int | None = None,
    ) -> str:
        self.messages.append(messages)
        return self.response


def _finding() -> AnalysisFinding:
    return AnalysisFinding(
        title="Missing DataGenerator class leading to import error",
        severity="high",
        description="The imported DataGenerator class does not exist.",
        recommendation="Use the actual data-generation function.",
        confidence=0.95,
        file_path="backend/stream/stream_processor.py",
    )


def _build_executable_suggestion() -> tuple[str, list[dict[str, str]]]:
    ai_service = _MockAIService(_SUGGESTED_PROCESSOR)
    fixer = CodeFixer(ai_service)

    async def generate():
        return await fixer.suggest(
            file_path="backend/stream/stream_processor.py",
            original_code=(
                "from backend.stream.data_generator import DataGenerator\n"
                "class StreamProcessor:\n"
                "    def process(self, value=None):\n"
                "        return self.generator.next_value()\n"
            ),
            finding=_finding(),
            related_files={
                "backend/stream/data_generator.py": _DATA_GENERATOR_SOURCE,
                "backend/core/anomaly_detector.py": _ANOMALY_DETECTOR_SOURCE,
                "backend/core/memory_manager.py": _MEMORY_MANAGER_SOURCE,
            },
        )

    suggestion = asyncio.run(generate())
    return suggestion.result.suggested_code, ai_service.messages[0]


@pytest.fixture
def generated_processor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, list[dict[str, str]], Path]:
    suggested_code, messages = _build_executable_suggestion()
    repository_root = tmp_path
    backend_dir = repository_root / "backend"
    stream_dir = backend_dir / "stream"
    core_dir = backend_dir / "core"
    stream_dir.mkdir(parents=True)
    core_dir.mkdir(parents=True)

    # Deliberately omit backend/__init__.py to match the remote repository.
    (stream_dir / "__init__.py").write_text("", encoding="utf-8")
    (core_dir / "__init__.py").write_text("", encoding="utf-8")
    (stream_dir / "stream_processor.py").write_text(
        suggested_code,
        encoding="utf-8",
    )
    (stream_dir / "data_generator.py").write_text(
        _DATA_GENERATOR_SOURCE,
        encoding="utf-8",
    )
    (core_dir / "anomaly_detector.py").write_text(
        _ANOMALY_DETECTOR_SOURCE,
        encoding="utf-8",
    )
    (core_dir / "memory_manager.py").write_text(
        _MEMORY_MANAGER_SOURCE,
        encoding="utf-8",
    )

    for module_name in (
        "backend.stream.stream_processor",
        "backend.stream.data_generator",
        "backend.stream",
        "backend.core.anomaly_detector",
        "backend.core.memory_manager",
        "backend.core",
        "backend",
    ):
        monkeypatch.delitem(sys.modules, module_name, raising=False)
    monkeypatch.syspath_prepend(str(repository_root))
    monkeypatch.chdir(repository_root)

    module = importlib.import_module("backend.stream.stream_processor")
    yield module.StreamProcessor, messages, repository_root

    for module_name in (
        "backend.stream.stream_processor",
        "backend.stream.data_generator",
        "backend.stream",
        "backend.core.anomaly_detector",
        "backend.core.memory_manager",
        "backend.core",
        "backend",
    ):
        sys.modules.pop(module_name, None)


def test_code_fixer_prompt_carries_verified_stream_contracts() -> None:
    messages = _build_messages(
        file_path="backend/stream/stream_processor.py",
        original_code="def process(self, value=None):\n    pass\n",
        finding=_finding(),
        related_files={
            "backend/stream/data_generator.py": _DATA_GENERATOR_SOURCE,
            "backend/core/anomaly_detector.py": _ANOMALY_DETECTOR_SOURCE,
            "backend/core/memory_manager.py": _MEMORY_MANAGER_SOURCE,
        },
        omitted_paths=[],
    )

    prompt = " ".join(
        " ".join(message["content"].split()) for message in messages
    )
    assert "process(self, value=None)" in prompt
    assert "numeric positional" in prompt
    assert "value= inputs" in prompt
    assert "a dictionary input reads cpu, ram, and network" in prompt
    assert "detect(values, current_value)" in prompt
    assert "add_data() and" in prompt
    assert "get_data()" in prompt
    assert "cpu, ram, network, anomaly, anomaly_score, and timestamp" in prompt
    assert "recent(0) returns []" in prompt
    assert "recent(None) returns all records" in prompt
    assert "missing, null, non-numeric, NaN, or infinite cpu value" in prompt
    assert "Never store records with cpu=None" in prompt
    assert "datetime.now(timezone.utc)" in prompt
    assert "cd backend; python main.py" in prompt
    assert "conflicts with those imports" in prompt
    assert "python -m backend.main" in prompt
    assert "predicted_cpu" in prompt
    assert "do not modify main.py, the README, or the existing /stream endpoint" in prompt


def test_code_fixer_returned_suggestion_uses_documented_backend_import_context(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
) -> None:
    processor_class, messages, backend_root = generated_processor
    processor = processor_class()

    assert processor.process(75.5)["cpu"] == 75.5
    assert processor.process(value=76.5)["cpu"] == 76.5
    assert processor.__class__.__module__ == "backend.stream.stream_processor"
    assert str(backend_root) in sys.path
    suggested_file = backend_root / "backend" / "stream" / "stream_processor.py"
    suggested_source = suggested_file.read_text(encoding="utf-8")
    assert "from backend.core.anomaly_detector import AnomalyDetector" in suggested_source
    assert "from backend.core.memory_manager import MemoryManager" in suggested_source
    assert "from backend.stream.data_generator import generate_data" in suggested_source
    assert processor.detector.__class__.__module__ == "backend.core.anomaly_detector"
    assert processor.memory.__class__.__module__ == "backend.core.memory_manager"
    generated_prompt = " ".join(
        " ".join(message["content"].split()) for message in messages
    )
    assert "use backend.core.* and backend.stream.* imports" in generated_prompt


def test_process_without_argument_generates_data_and_returns_stream_contract(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()

    result = processor.process()

    assert set(result) == {
        "cpu",
        "ram",
        "network",
        "anomaly",
        "anomaly_score",
        "timestamp",
    }
    assert result["cpu"] == 51.25
    assert result["ram"] == 62.5
    assert result["network"] == 12.75
    assert result["anomaly"] is False
    assert result["anomaly_score"] == 5.12
    assert isinstance(result["timestamp"], str)
    assert datetime.fromisoformat(result["timestamp"]).utcoffset() == timedelta(0)
    assert processor.detector.calls == [([], 51.25)]
    assert processor.memory.get_data() == [result]
    generator = importlib.import_module("backend.stream.data_generator")
    assert generator.GENERATED == [
        {"cpu": 51.25, "ram": 62.5, "network": 12.75}
    ]


@pytest.mark.parametrize(
    ("call", "expected_cpu"),
    [
        (lambda processor: processor.process(75.5), 75.5),
        (lambda processor: processor.process(value=75.5), 75.5),
    ],
)
def test_numeric_inputs_return_same_stream_keys_and_integrate_detector_memory(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
    call,
    expected_cpu: float,
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()

    result = call(processor)

    assert set(result) == {
        "cpu",
        "ram",
        "network",
        "anomaly",
        "anomaly_score",
        "timestamp",
    }
    assert result["cpu"] == expected_cpu
    assert result["ram"] is None
    assert result["network"] is None
    assert result["anomaly"] is False
    assert result["anomaly_score"] == 7.55
    assert datetime.fromisoformat(result["timestamp"]).utcoffset() == timedelta(0)
    assert processor.detector.calls == [([], expected_cpu)]
    assert processor.memory.get_data() == [result]
    generator = importlib.import_module("backend.stream.data_generator")
    assert generator.GENERATED == []


def test_dictionary_input_preserves_metrics_and_returns_same_stream_keys(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()
    data = {"cpu": "95", "ram": 72, "network": 18, "unrelated": "ignored"}

    result = processor.process(data)

    assert set(result) == {
        "cpu",
        "ram",
        "network",
        "anomaly",
        "anomaly_score",
        "timestamp",
    }
    assert result["cpu"] == 95.0
    assert result["ram"] == 72.0
    assert result["network"] == 18.0
    assert result["anomaly"] is True
    assert result["anomaly_score"] == 9.5
    assert datetime.fromisoformat(result["timestamp"]).utcoffset() == timedelta(0)
    assert processor.detector.calls == [([], 95.0)]
    assert processor.memory.get_data() == [result]
    generator = importlib.import_module("backend.stream.data_generator")
    assert generator.GENERATED == []


def test_process_uses_prior_cpu_values_from_memory_for_detection(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()

    first = processor.process(40)
    second = processor.process({"cpu": 90, "ram": 50, "network": 20})

    assert first["cpu"] == 40
    assert second["cpu"] == 90
    assert processor.detector.calls == [([], 40.0), ([40.0], 90.0)]
    assert processor.memory.get_data() == [first, second]


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"ram": 50},
        {"cpu": None},
        {"cpu": "not-a-number"},
        {"cpu": float("nan")},
        {"cpu": float("inf")},
        {"cpu": True},
    ],
)
def test_process_rejects_dictionary_with_missing_or_invalid_cpu_without_side_effects(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
    data: dict[str, Any],
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()

    with pytest.raises(ValueError, match="cpu"):
        processor.process(data)

    assert processor.detector.calls == []
    assert processor.memory.get_data() == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, "not-a-number"])
def test_process_rejects_invalid_numeric_cpu_without_side_effects(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
    value: Any,
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()

    with pytest.raises(ValueError, match="cpu"):
        processor.process(value)

    assert processor.detector.calls == []
    assert processor.memory.get_data() == []


def test_recent_obeys_zero_none_and_positive_limit_semantics(
    generated_processor: tuple[Any, list[dict[str, str]], Path],
) -> None:
    processor_class, _, _ = generated_processor
    processor = processor_class()
    records = [processor.process(cpu) for cpu in (10, 20, 30, 40)]

    assert processor.recent(0) == []
    assert processor.recent(None) == records
    assert processor.recent(2) == records[-2:]
    assert processor.recent(1) == records[-1:]
