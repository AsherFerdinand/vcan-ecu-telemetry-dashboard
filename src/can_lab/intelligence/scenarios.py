"""Reproducible injections. Ground truth is returned separately from detector input."""
from dataclasses import dataclass, asdict, replace
import math
import numpy as np
from .models import SignalSeries, Frame


@dataclass(frozen=True)
class Fault:
    kind: str
    start_s: float
    duration_s: float
    magnitude: float = 1.0
    seed: int = 42
    signal: str | None = None
    frame_id: int | None = None

    def __post_init__(self):
        if self.kind not in ('missing','delay','burst','frozen','spike','drift','noise'):
            raise ValueError('unsupported fault')
        if any(isinstance(v,bool) or not math.isfinite(v) for v in (self.start_s,self.duration_s,self.magnitude)) or self.start_s<0 or self.duration_s<=0:
            raise ValueError('finite fault settings and positive duration required')
        if type(self.seed) is not int or (self.frame_id is not None and not 0<=self.frame_id<=0x7ff):
            raise ValueError('invalid seed or frame ID')
        if self.kind in ('delay','burst') and self.magnitude<=0:
            raise ValueError('positive timing magnitude required')
        if self.kind=='burst' and (self.magnitude != int(self.magnitude) or self.magnitude>100):
            raise ValueError('burst magnitude must be 1–100 additional frames per release')

    def label(self):
        return {**asdict(self), 'end_s':self.start_s+self.duration_s, 'origin':'synthetic injection'}


def inject_signal(original: SignalSeries, faults: list[Fault]) -> tuple[SignalSeries,list[dict]]:
    values=original.values.copy(); timestamps=original.timestamps_s.copy(); labels=[]
    for fault in faults:
        if fault.signal != original.signal or fault.frame_id not in (None,original.frame_id):
            raise ValueError('fault target does not match selected series')
        if fault.kind in ('delay','burst'): raise ValueError('timing injections require real frame observations')
        selected=(timestamps>=fault.start_s)&(timestamps<fault.start_s+fault.duration_s)
        indices=np.flatnonzero(selected)
        if not len(indices): raise ValueError('fault does not intersect observations')
        if fault.kind=='missing':values[selected]=np.nan
        elif fault.kind=='frozen':values[selected]=values[indices[0]]
        elif fault.kind=='spike':values[selected]+=fault.magnitude
        elif fault.kind=='drift':values[selected]+=fault.magnitude*(timestamps[selected]-fault.start_s)/fault.duration_s
        elif fault.kind=='noise':values[selected]+=np.random.default_rng(fault.seed).normal(0,abs(fault.magnitude),len(indices))
        labels.append(fault.label())
    return SignalSeries(timestamps,values,original.source_indices.copy(),original.signal,original.unit,
                        original.frame_id,{**original.provenance,'modified':'synthetic fault injection'}),labels


def inject_frames(original: list[Frame], faults: list[Fault]) -> tuple[list[Frame],list[dict]]:
    rows=list(original); labels=[]; next_index=max((r.index for r in rows),default=-1)+1
    for fault in faults:
        if fault.kind not in ('missing','delay','burst') or fault.frame_id is None or fault.signal is not None:
            raise ValueError('frame injection requires a CAN ID and missing/delay/burst kind')
        selected=[r for r in rows if r.frame_id==fault.frame_id and fault.start_s<=r.timestamp_s<fault.start_s+fault.duration_s]
        if not selected:raise ValueError('fault does not intersect frames')
        keys={r.index for r in selected}
        if fault.kind=='missing': rows=[r for r in rows if r.index not in keys]
        elif fault.kind=='delay': rows=[replace(r,timestamp_s=r.timestamp_s+fault.magnitude) if r.index in keys else r for r in rows]
        else:
            times=np.array([r.timestamp_s for r in original if r.frame_id==fault.frame_id])
            gaps=np.diff(np.sort(times));positive=gaps[gaps>0]
            spacing=float(np.median(positive)) if len(positive) else .01
            for row in selected:
                for k in range(int(fault.magnitude)):
                    # Additional arrivals within the observed median release spacing:
                    # no bit-rate/physical capacity or arbitration claim.
                    rows.append(replace(row,index=next_index,timestamp_s=row.timestamp_s+(k+1)*spacing*.9/(fault.magnitude+1)))
                    next_index+=1
        labels.append(fault.label())
    return sorted(rows,key=lambda r:r.timestamp_s),labels


def nominal_signal(count: int = 10000, *, source_id: str = 'synthetic-nominal', phase: int = 0) -> SignalSeries:
    """Vectorised original simulator speed equation, integer km/h, 100 ms schedule.

    No raw frames claimed: this scalable signal-only fixture reuses the original
    sine model. Small CAN experiments separately reuse workbench.network transport.
    """
    if type(count) is not int or count<10:raise ValueError('at least ten observations required')
    step=np.arange(count)+phase
    values=(30+70*(.5+.5*np.sin(step*.02))).astype(int).astype(float)
    return SignalSeries(np.arange(count)*.1,values,np.arange(count),'speed_kmh','km/h',None,
                        {'source_id':source_id,'selection':'nominal','time_basis':'relative','origin':'original simulator equation; signal-only synthetic fixture','period_s':.1})


def nominal_can() -> tuple[list[Frame],dict]:
    from ..workbench import network, Node
    experiment=network([Node('Synthetic powertrain',0x100,10),Node('Synthetic battery',0x200,20)],duration_ms=10000)
    return [Frame(r['index'],r['timestamp_ms']/1000,r['frame_id'],r['payload_hex']) for r in experiment['events']],experiment
