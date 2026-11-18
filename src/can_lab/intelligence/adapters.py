"""Existing telemetry/Recording/CAN adapters; no resampling or fabricated frames."""
import numpy as np
from .models import SignalSeries, Frame
from ..recording import numeric


def from_samples(samples, signal: str, *, include_missing: bool = False) -> SignalSeries:
    """Canonical samples are sparse: optional absence is not a sensor dropout.

    A caller may explicitly declare a dense selected signal with include_missing.
    Original sample indices survive selection; independent frame rows are not joined.
    """
    from ..telemetry import CANONICAL_UNITS
    if signal not in CANONICAL_UNITS:raise ValueError('unknown canonical signal')
    selected=[(i,s) for i,s in enumerate(samples) if include_missing or getattr(s,signal) is not None]
    if not selected:raise ValueError('selected optional signal is absent')
    return SignalSeries(np.array([s.timestamp_s for _,s in selected],dtype=float),
        np.array([getattr(s,signal) if getattr(s,signal) is not None else np.nan for _,s in selected],dtype=float),
        np.array([i for i,_ in selected]),signal,CANONICAL_UNITS[signal],None,
        {'source_id':selected[0][1].source,'selection':'unlabelled','origin':'canonical telemetry','time_basis':selected[0][1].time_basis,
         'missing_policy':'dense selected signal explicitly declared' if include_missing else 'sparse optional absences excluded; no dropout inference'})


def from_recording(recording, signal: str) -> SignalSeries:
    """Sparse CAN selects only rows carrying selected mapped signal, never fills.

    Decoded workbook rows include missing cells. Unknown units stay unknown; raw
    numeric cells may be screened separately but are not relabelled engineering units.
    """
    from ..recording import CANONICAL_UNITS
    metadata=recording.metadata.get('signals',{}).get(signal,{})
    rows=recording.observations
    if recording.metadata.get('data_kind')=='decoded_raw_can':
        rows=[row for row in rows if row.values.get(signal) is not None or metadata.get('source_column') in row.raw]
    if not rows or not any(signal in row.values for row in rows):raise ValueError('signal not available')
    values=[]
    for row in rows:
        value=numeric(row.values.get(signal))
        if value is None and metadata.get('unit_status')=='unverified':
            value=numeric(row.raw.get(metadata.get('source_column')))
        values.append(value if value is not None else np.nan)
    unit=metadata.get('canonical_unit') if metadata.get('unit_status') in ('verified','dbc_declared','declared','source_documented','user_declared') else None
    return SignalSeries(np.array([r.timestamp_s if r.timestamp_s is not None else np.nan for r in rows],dtype=float),
        np.array(values,dtype=float),np.array([r.row_number for r in rows]),signal,unit,
        metadata.get('frame_id'),{'source_id':recording.metadata.get('sha256',recording.metadata.get('source_filename','recording')),
        'selection':'unlabelled','time_basis':recording.metadata.get('normalized_time_basis'),'origin':'existing Recording; no inferred alignment','signal_metadata':metadata,
        'recording_metadata':{k:v for k,v in recording.metadata.items() if k not in ('can_frames','can_definitions')}})


def frames_from_recording(recording) -> list[Frame]:
    return [Frame(r['frame_index'],r['timestamp_s'],r['arbitration_id'],r['payload_hex'],r['channel'])
            for r in recording.metadata.get('can_frames',[])]


def from_dbc_signal(recording, frame_id: int, signal: str) -> SignalSeries:
    """Direct original DBC signal, without inventing a canonical mapping."""
    definition=recording.metadata.get('can_definitions',{}).get(str(frame_id),{})
    spec=definition.get('signals',{}).get(signal)
    if spec is None:raise ValueError('unknown selected DBC signal')
    rows=[row for row in recording.metadata.get('can_frames',[]) if row['arbitration_id']==frame_id and signal in row.get('decoded_signals',{})]
    if not rows:raise ValueError('no decoded frames for selection')
    return SignalSeries(np.array([r['timestamp_s'] for r in rows],dtype=float),
        np.array([r['decoded_signals'][signal] for r in rows],dtype=float),
        np.array([r['frame_index'] for r in rows]),signal,spec.get('unit'),frame_id,
        {'source_id':recording.metadata.get('sha256','raw-can'),'selection':'unlabelled',
         'origin':'original DBC signal; physical accuracy not established','time_basis':recording.metadata.get('normalized_time_basis'),
         'dbc':recording.metadata.get('dbc'),'definition':spec})
