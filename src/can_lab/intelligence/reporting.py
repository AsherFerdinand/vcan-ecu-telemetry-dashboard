"""Versioned JSON and flat event CSV over the same evidence; no HTML renderer."""
import csv
from dataclasses import asdict, is_dataclass
import io
import json
import math
import numpy as np

LIMITATIONS = [
    'Findings are candidate anomalies, not diagnostic trouble codes or confirmed ECU failures.',
    'Configured engineering limits and expected variation require vehicle/application evidence.',
    'Unlabelled recordings have no detection accuracy; synthetic accuracy does not establish real-vehicle performance.',
    'Isolation Forest measures similarity to selected nominal data, not physical correctness.',
    'No automatic unit, current-polarity, clock, ECU-identity or cross-signal alignment inference.',
]


def clean(value):
    if is_dataclass(value):return clean(asdict(value))
    if isinstance(value,dict):return {str(k):clean(v) for k,v in value.items()}
    if isinstance(value,(tuple,list,np.ndarray)):return [clean(v) for v in value]
    if isinstance(value,(np.integer,)):return int(value)
    if isinstance(value,(float,np.floating)):return float(value) if math.isfinite(value) else None
    if isinstance(value,np.bool_):return bool(value)
    return value


def report_json(report: dict) -> str:
    return json.dumps(clean(report),indent=2,allow_nan=False)


def events_csv(report: dict) -> str:
    output=io.StringIO(newline='')
    names=['schema_version','start_s','end_s','frame_id','signal','method','kind','severity','observed','expected','evidence']
    writer=csv.DictWriter(output,fieldnames=names);writer.writeheader()
    for event in report.get('events',[]):
        row=clean(event)
        for key in ('observed','expected','evidence'):row[key]=json.dumps(row[key],allow_nan=False)
        writer.writerow(row)
    return output.getvalue()
