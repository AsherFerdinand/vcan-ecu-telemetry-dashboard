"""Arrival-order timing analysis; no sorting, bus occupancy or hardware diagnosis."""
from dataclasses import dataclass
import math
import numpy as np
from .models import Frame, DiagnosticEvent


@dataclass(frozen=True)
class TimingConfig:
    missing_factor: float = 2.5
    burst_factor: float = 0.5
    jitter_tolerance_s: float = 0.02
    resolution_s: float = 0.001

    def __post_init__(self):
        if not all(math.isfinite(v) and v > 0 for v in vars(self).values()):
            raise ValueError('finite positive timing settings required')
        if self.missing_factor <= 1 or self.burst_factor >= 1:
            raise ValueError('missing factor >1 and burst factor <1 required')


def communication_health(frames: list[Frame], *, definitions: dict | None = None,
                         periods_s: dict[int, float] | None = None,
                         nominal_periods_s: dict[int, float] | None = None,
                         ecu_mapping: dict[int, str] | None = None,
                         config: TimingConfig = TimingConfig()) -> dict:
    """DBC period > explicit setting > caller's separately estimated nominal period.

    Definitions use existing can_recording definition structure, extended with
    cycle_time_ms/transmitters. Identity includes channel to avoid merging buses.
    Duplicate means equal payload AND equal timestamp within resolution; periodic
    unchanged payloads are not automatically duplicates. No implicit estimates.
    """
    periods_s = periods_s or {}; nominal_periods_s = nominal_periods_s or {}
    for period in [*periods_s.values(), *nominal_periods_s.values()]:
        if not math.isfinite(period) or period <= 0:
            raise ValueError('periods must be positive finite seconds')
    groups = {}
    for frame in frames:
        groups.setdefault((frame.channel, frame.frame_id), []).append(frame)
    statistics = []; events = []
    for (channel, identifier), rows in sorted(groups.items()):
        definition = (definitions or {}).get(str(identifier))
        cycle = definition.get('cycle_time_ms') if definition else None
        period = cycle/1000 if cycle is not None and cycle > 0 else periods_s.get(identifier)
        reference = 'DBC cycle time' if cycle is not None and cycle > 0 else 'explicit configuration'
        if period is None:
            period = nominal_periods_s.get(identifier); reference = 'separate nominal-data estimate'
        if period is None: reference = 'unavailable'
        transmitters = definition.get('transmitters', []) if definition else []
        ecu = (ecu_mapping or {}).get(identifier)
        associations = [ecu] if ecu else [name for name in transmitters if name and name != 'Vector__XXX']
        before = None; intervals = []; counts = {}
        def alarm(kind, row, observed, expected, prior=None):
            counts[kind] = counts.get(kind, 0)+1
            events.append(DiagnosticEvent('communication', kind,
                row.timestamp_s if math.isfinite(row.timestamp_s) else None,
                row.timestamp_s if math.isfinite(row.timestamp_s) else None,
                None, identifier, 'Warning', observed, expected,
                {'source_index': row.index, 'previous_source_index': prior.index if prior else None,
                 'channel': channel, 'previous_timestamp_s':prior.timestamp_s if prior and math.isfinite(prior.timestamp_s) else None,
                 'detected_at_s':row.timestamp_s if math.isfinite(row.timestamp_s) else None,'period_reference': reference}))
        if definitions is not None and definition is None:
            alarm('unknown_identifier', rows[0], hex(identifier), 'selected DBC identifier')
        for row in rows:
            if not math.isfinite(row.timestamp_s):
                alarm('invalid_timestamp', row, None, 'finite seconds'); before = None; continue
            if definition and len(row.payload_hex)//2 != definition['length']:
                alarm('dlc_mismatch', row, len(row.payload_hex)//2, definition['length'])
            if before is not None:
                dt = row.timestamp_s-before.timestamp_s
                if len(row.payload_hex) != len(before.payload_hex):
                    alarm('dlc_change', row, len(row.payload_hex)//2, len(before.payload_hex)//2, before)
                if dt < 0:
                    alarm('out_of_order', row, dt, 'nonnegative interval', before)
                elif dt <= config.resolution_s/2:
                    alarm('unresolved_interval', row, dt, f'> {config.resolution_s/2} s', before)
                    if row.payload_hex.lower() == before.payload_hex.lower():
                        alarm('duplicate_candidate', row, row.payload_hex, 'distinct timestamp or payload', before)
                else:
                    intervals.append(dt)
                    if period is not None and period >= config.resolution_s:
                        if dt > period*config.missing_factor + config.resolution_s:
                            alarm('missing_candidate', row, dt, {'period_s': period, 'factor': config.missing_factor}, before)
                        if dt < period*config.burst_factor - config.resolution_s:
                            alarm('burst_candidate', row, dt, {'period_s': period, 'factor': config.burst_factor}, before)
                        if abs(dt-period) > config.jitter_tolerance_s + config.resolution_s:
                            alarm('timing_deviation', row, dt-period, {'tolerance_s': config.jitter_tolerance_s}, before)
            before = row
        a = np.array(intervals)
        duration = rows[-1].timestamp_s-rows[0].timestamp_s
        valid_order = not any(counts.get(k) for k in ('out_of_order','invalid_timestamp','unresolved_interval'))
        statistics.append({'channel': channel, 'frame_id': identifier, 'count': len(rows),
            'frequency_hz': (len(rows)-1)/duration if valid_order and duration > 0 else None,
            'interval_mean_s': float(a.mean()) if len(a) else None,
            'interval_std_s': float(a.std()) if len(a) else None,
            'interval_min_s': float(a.min()) if len(a) else None,
            'interval_max_s': float(a.max()) if len(a) else None,
            'rms_jitter_s': float(np.sqrt(np.mean((a-period)**2))) if len(a) and period else None,
            'expected_period_s': period, 'period_reference': reference, 'counts': counts,
            'ecus': associations, 'last_seen_s': max((r.timestamp_s for r in rows if math.isfinite(r.timestamp_s)), default=None),
            'health': 'Insufficient data' if len(a)<2 or period is None or period<config.resolution_s else 'Warning' if counts else 'Normal'})
    return {'statistics': statistics, 'events': events,
            'limitations': ['Arrival timestamps, not wire occupancy; no physical bus utilisation or ECU hardware failure inference.',
                            'No leading/trailing silence inferred without an explicit acquisition horizon.',
                            'Unknown IDs require a selected DBC. Missing candidates do not prove dropped frames.']}


def estimate_periods(frames: list[Frame]) -> dict[int, float]:
    """Call only on separately selected nominal acquisition; robust median >0 gaps."""
    times = {}
    for row in frames: times.setdefault((row.channel, row.frame_id), []).append(row.timestamp_s)
    estimates = {}
    for (_, identifier), t in times.items():
        d = np.diff(t); d = d[np.isfinite(d) & (d > 0)]
        if len(d): estimates.setdefault(identifier, []).extend(d)
    return {identifier: float(np.median(d)) for identifier, d in estimates.items()}


def ecu_health(communication: dict, signal_events: list[DiagnosticEvent]) -> list[dict]:
    """Aggregate only declared associations. No unexplained numerical health score."""
    groups={}
    for message in communication['statistics']:
        for name in message['ecus']:
            group=groups.setdefault(name,{'ecu':name,'messages':[],'signal_anomalies':0,'active_events':0,'last_seen_s':None})
            group['messages'].append({k:message[k] for k in ('channel','frame_id','frequency_hz','expected_period_s','rms_jitter_s','health','counts')})
            group['signal_anomalies']+=sum(e.frame_id==message['frame_id'] for e in signal_events)
            group['active_events']+=sum(message['counts'].values())
            if message['last_seen_s'] is not None:group['last_seen_s']=max(group['last_seen_s'] or message['last_seen_s'],message['last_seen_s'])
    for group in groups.values():
        group['active_events']+=group['signal_anomalies']
        group['health']='Warning' if group['active_events'] else 'Insufficient data' if any(m['health']=='Insufficient data' for m in group['messages']) else 'Normal'
    return list(groups.values())
