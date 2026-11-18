"""Reproduce v0.5 measurements. Each size runs in a fresh subprocess.

Run from the repository root. Writes requested outputs exclusively; exact memory
bytes stay in JSON, terminal displays use decimal sizes. No research files needed.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from dataclasses import replace
import numpy as np
from can_lab.intelligence.__main__ import experiment
from can_lab.intelligence.reporting import report_json
from can_lab.intelligence.scenarios import nominal_signal
from can_lab.intelligence.investigation import investigate
from can_lab.intelligence.signals import SignalConfig
from can_lab.intelligence.ml import MLConfig
from can_lab.artifacts import format_size


def measure(count):
    start=time.perf_counter()
    series=nominal_signal(count,source_id='benchmark-evaluation')
    training=nominal_signal(min(count,10000),source_id='benchmark-training',phase=37)
    generation=time.perf_counter()-start
    start=time.perf_counter()
    result=investigate(series,nominal=training,signal_config=SignalConfig(minimum=0,maximum=110,max_rate_per_s=40))
    total=time.perf_counter()-start
    try:
        import resource
        peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1 if sys.platform=='darwin' else 1024)
    except ImportError:peak=None
    report=result['report']
    return {'signal_observations':count,'raw_can_frames':0,'extracted_feature_rows':count,
            'eligible_evaluation_rows':int(result['universe'].sum()),'generation_seconds':generation,
            'pipeline_seconds':total,'feature_seconds':report['timings']['feature_seconds'],
            'engineering_and_statistical_seconds':report['timings']['engineering_and_statistical_seconds'],
            'engineering_seconds':report['timings']['engineering_seconds'],
            'statistical_seconds':report['timings']['statistical_seconds'],
            'ml_feature_seconds':report['ml']['feature_seconds'],'ml_training_seconds':report['ml']['training_seconds'],
            'ml_inference_seconds':report['ml']['inference_seconds'],'peak_process_rss_bytes':peak,
            'diagnostic_events':len(report['events']),'training_rows':report['ml']['training_rows']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker',type=int)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--sizes',type=int,nargs='+',default=[10000,100000,1000000])
    args=parser.parse_args()
    if args.worker:
        print(json.dumps(measure(args.worker)));return
    if args.output is None:parser.error('--output required')
    if args.output.exists():raise FileExistsError(args.output)
    measurements=[]
    for size in args.sizes:
        result=subprocess.run([sys.executable,__file__,'--worker',str(size)],check=True,capture_output=True,text=True)
        row=json.loads(result.stdout);measurements.append(row)
        print(f"{size:,} signal rows: {row['pipeline_seconds']:.2f} s, peak RSS {format_size(row['peak_process_rss_bytes']) if row['peak_process_rss_bytes'] else 'unavailable'}",flush=True)
    comparisons={}
    for kind in ('nominal','spike','drift','noise','frozen','missing'):
        report=experiment(10000,kind)['report']
        comparisons[kind]={'configuration':report['configuration'],'ml':report['ml'],
                           'evaluation':report['evaluation'],'timings':report['timings'],'injection':report['injection']}
    # Deliberate legitimate transition (not fault-labelled): experiment covers
    # smooth original sine, this case adds a declared legitimate operating step.
    series=nominal_signal(10000,source_id='legitimate-step')
    values=series.values.copy();values[4000:]+=10
    series=replace(series,values=values)
    report=investigate(series,nominal=nominal_signal(10000,source_id='transition-training',phase=37),
        signal_config=SignalConfig(minimum=0,maximum=110,max_rate_per_s=40),labels=[])['report']
    comparisons['legitimate_transition']={'evaluation':report['evaluation'],'configuration':report['configuration'],
                                        'timings':report['timings'],'ml':report['ml']}
    output={'schema':'vcan-diagnostics-benchmark-1','environment':{'platform':platform.platform(),
            'python':platform.python_version(),'cpu_count':os.cpu_count(),'scope':'Linux container measurements, not Windows performance'},
            'measurements':measurements,'comparisons':comparisons,
            'memory_method':'Fresh subprocess process high-water RSS including interpreter, imports, data, features, model and events; not incremental allocation.'}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('x',encoding='utf-8') as stream:stream.write(report_json(output))

if __name__=='__main__':main()
