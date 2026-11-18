"""Diagnostic event schema 1 and read-only columnar detector inputs."""
from dataclasses import dataclass, field, asdict
from typing import Any
import numpy as np


@dataclass(frozen=True)
class SignalSeries:
    timestamps_s: np.ndarray
    values: np.ndarray
    source_indices: np.ndarray
    signal: str
    unit: str | None = None
    frame_id: int | None = None
    provenance: dict = field(default_factory=dict)

    def __post_init__(self):
        arrays = (self.timestamps_s, self.values, self.source_indices)
        if len(self.values)==0:raise ValueError('at least one observation required')
        if any(a.ndim != 1 for a in arrays) or len({len(a) for a in arrays}) != 1:
            raise ValueError('aligned one-dimensional arrays required')
        if not self.signal or len(np.unique(self.source_indices)) != len(self.values):
            raise ValueError('signal and unique original source references required')
        # Inputs are borrowed, not copied. Algorithms never mutate these arrays.

    def subset(self, start: int, end: int) -> 'SignalSeries':
        return SignalSeries(self.timestamps_s[start:end], self.values[start:end],
                            self.source_indices[start:end], self.signal, self.unit,
                            self.frame_id, self.provenance)


@dataclass(frozen=True, slots=True)
class Frame:
    index: int
    timestamp_s: float
    frame_id: int
    payload_hex: str
    channel: str = 'virtual'

    def __post_init__(self):
        if type(self.index) is not int or self.index < 0 or isinstance(self.timestamp_s,bool) or not isinstance(self.timestamp_s,(int,float)):
            raise ValueError('nonnegative source index and numeric timestamp required')
        if type(self.frame_id) is not int or not 0 <= self.frame_id <= 0x7ff:
            raise ValueError('only standard classical CAN supported')
        try:
            payload = bytes.fromhex(self.payload_hex)
        except ValueError as exc:
            raise ValueError('invalid hex payload') from exc
        if len(payload) > 8 or len(self.payload_hex) != len(payload)*2:
            raise ValueError('classical payload requires 0–8 bytes, no spaces')


@dataclass(frozen=True)
class DiagnosticEvent:
    method: str
    kind: str
    start_s: float | None
    end_s: float | None
    signal: str | None
    frame_id: int | None
    severity: str
    observed: Any
    expected: Any
    evidence: dict
    schema_version: str = 'vcan-diagnostic-event-1'

    def to_dict(self) -> dict:
        return asdict(self)


def finite_or_none(value):
    return float(value) if np.isfinite(value) else None


def mask_events(series: SignalSeries, mask: np.ndarray, method: str, kind: str,
                expected: Any, evidence_values: np.ndarray | None = None) -> list[DiagnosticEvent]:
    """Consecutive alarm rows -> one event; split at unknown/reversed clock or gap.

    Exact sample masks remain separate for evaluation. Evidence retains bounded
    endpoint references and extrema, not a copy of every sample.
    """
    if len(mask) != len(series.values):
        raise ValueError('unaligned alarm mask')
    indices = np.flatnonzero(mask)
    if not len(indices):
        return []
    t = series.timestamps_s
    dt = np.diff(t)
    positive = dt[np.isfinite(dt) & (dt > 0)]
    typical = float(np.median(positive)) if len(positive) else float('inf')
    boundaries = np.flatnonzero((np.diff(indices) != 1) | ~np.isfinite(t[indices[1:]]) |
                               ~np.isfinite(t[indices[:-1]]) | (np.diff(t[indices]) <= 0) |
                               (np.diff(t[indices]) > 5*typical)) + 1
    values = series.values if evidence_values is None else evidence_values
    result = []
    for run in np.split(indices, boundaries):
        v = values[run]; finite = v[np.isfinite(v)]
        result.append(DiagnosticEvent(method, kind, finite_or_none(t[run[0]]),
            finite_or_none(t[run[-1]]), series.signal, series.frame_id, 'Warning',
            {'first': finite_or_none(v[0]), 'minimum': float(finite.min()) if len(finite) else None,
             'maximum': float(finite.max()) if len(finite) else None}, expected,
            {'first_source_index': int(series.source_indices[run[0]]),
             'last_source_index': int(series.source_indices[run[-1]]), 'sample_count': len(run),
             'interpretation': 'candidate anomaly; not confirmed hardware failure'}))
    return result
