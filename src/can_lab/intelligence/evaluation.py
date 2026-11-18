"""Explicit sample universe and interval-event matching. Not used by inference."""
import numpy as np
from .models import SignalSeries, DiagnosticEvent


def metrics(tp: int, fp: int, tn: int, fn: int) -> dict:
    def ratio(a,b):return a/b if b else None
    precision=ratio(tp,tp+fp);recall=ratio(tp,tp+fn)
    return {'tp':tp,'fp':fp,'tn':tn,'fn':fn,'precision':precision,'recall':recall,
            'f1':ratio(2*tp,2*tp+fp+fn),'false_positive_rate':ratio(fp,fp+tn)}


def evaluate(series: SignalSeries, mask: np.ndarray, events: list[DiagnosticEvent], labels: list[dict], *,
             universe: np.ndarray | None = None) -> dict:
    if len(mask)!=len(series.values):raise ValueError('unaligned predictions')
    universe=np.isfinite(series.timestamps_s) if universe is None else np.asarray(universe,dtype=bool)
    if len(universe)!=len(mask):raise ValueError('unaligned universe')
    # Filter by actual target. Frame-only faults do not become signal labels.
    labels=[label for label in labels if label.get('signal')==series.signal and label.get('frame_id') in (None,series.frame_id)]
    truth=np.zeros(len(mask),dtype=bool);intervals=[]
    for label in labels:
        selected=(series.timestamps_s>=label['start_s'])&(series.timestamps_s<label['end_s'])&universe
        truth|=selected
        if selected.any():intervals.append((label['start_s'],label['end_s']))
    # Overlapping/touching injections become one fault episode, avoiding double
    # credit for one alarm. Half-open truth boundaries; sample alarms are points.
    merged=[]
    for start,end in sorted(intervals):
        if merged and start<=merged[-1][1]:merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:merged.append((start,end))
    hits=set();latencies=[];false_events=0;duplicate_alarms=0
    for alarm in sorted(events,key=lambda e:e.start_s if e.start_s is not None else float('inf')):
        if alarm.signal!=series.signal or alarm.start_s is None or alarm.end_s is None:continue
        candidates=[i for i,(start,end) in enumerate(merged) if alarm.start_s<end and alarm.end_s>=start]
        unmatched=[i for i in candidates if i not in hits]
        if unmatched:
            i=unmatched[0];hits.add(i);latencies.append(max(0.,alarm.evidence.get('detected_at_s',alarm.start_s)-merged[i][0]))
        elif candidates:duplicate_alarms+=1
        else:false_events+=1
    sample=metrics(int(np.sum(mask&truth&universe)),int(np.sum(mask&~truth&universe)),
                   int(np.sum(~mask&~truth&universe)),int(np.sum(~mask&truth&universe)))
    tp=len(hits);fn=len(merged)-tp
    event=metrics(tp,false_events,0,fn)
    event['tn']=None;event['false_positive_rate']=None
    event.update({'duplicate_alarms':duplicate_alarms,'latencies_s':latencies,
                  'mean_latency_s':float(np.mean(latencies)) if latencies else None})
    return {'sample':sample,'event':event,'universe_rows':int(universe.sum()),
            'policy':'Finite-time selected rows; missing numeric measurements remain in universe. Half-open injected intervals; overlapping faults merged. One alarm matches at most one fault; repeated matches counted separately, not additional TP. Event TN/FPR undefined.'}


def evaluate_frame_scenarios(nominal_frames, communication: dict, labels: list[dict]) -> dict:
    """Synthetic-only reference-slot evaluation, per (channel, ID).

    Missing/deviation candidates cover intervening nominal slots; burst/duplicate
    candidates map to the nearest nominal release slot. Additional frames have no
    independent TN slots. Detection latency uses the actual later arrival, not the
    retrospective start of a gap. No model or real-data accuracy claim.
    """
    from dataclasses import replace
    from .models import mask_events
    groups={}
    for frame in nominal_frames:groups.setdefault((frame.channel,frame.frame_id),[]).append(frame)
    results={}
    for (channel,identifier),rows in groups.items():
        t=np.array([r.timestamp_s for r in rows]);idx=np.array([r.index for r in rows])
        s=SignalSeries(t,np.zeros(len(rows)),idx,'__reference_frame_slot__',None,identifier)
        mask=np.zeros(len(rows),dtype=bool);alarm_events=[]
        for alarm in communication['events']:
            if alarm.frame_id!=identifier or alarm.evidence.get('channel')!=channel:continue
            before=alarm.evidence.get('previous_timestamp_s');detected=alarm.evidence.get('detected_at_s')
            if detected is None:continue
            selected=np.zeros(len(rows),dtype=bool)
            if alarm.kind in ('missing_candidate','timing_deviation') and before is not None:
                selected=(t>before+1e-9)&(t<detected-1e-9)
            elif alarm.kind in ('burst_candidate','duplicate_candidate') and len(t):
                selected[np.argmin(np.abs(t-detected))]=True
            if selected.any():
                mask|=selected
                for e in mask_events(s,selected,'communication',alarm.kind,alarm.expected):
                    alarm_events.append(replace(e,evidence={**e.evidence,'detected_at_s':detected}))
        relevant=[{**label,'signal':s.signal} for label in labels if label.get('frame_id')==identifier and label.get('signal') is None]
        evaluation=evaluate(s,mask,alarm_events,relevant)
        evaluation['policy']='Synthetic nominal release slots, per channel/ID. Gap candidates mark intervening slots; bursts map to nearest slot. Extra frames have no independent TN slots. '+evaluation['policy']
        results[f'{channel}/{hex(identifier)}']=evaluation
    return results
