"""Reproducible experiments and supported-file diagnostics without Streamlit."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
from .scenarios import nominal_signal, Fault, inject_signal, nominal_can, inject_frames
from .signals import SignalConfig
from .investigation import investigate
from .reporting import report_json, events_csv
from .adapters import from_samples, from_recording, frames_from_recording, from_dbc_signal


def experiment(count=10000, kind='spike'):
    nominal=nominal_signal(min(count,10000),source_id='synthetic-training',phase=37)
    original=nominal_signal(count,source_id='synthetic-evaluation',phase=0)
    start=count*.1*.4;duration=count*.1*.1
    config=SignalConfig(minimum=0,maximum=110,max_rate_per_s=40,frozen_s=1,variation_expected=True)
    faults=[] if kind=='nominal' else [Fault(kind,start,duration,80 if kind in ('spike','drift') else 15,signal='speed_kmh')]
    modified,labels=inject_signal(original,faults)
    return investigate(modified,signal_config=config,nominal=nominal,labels=labels,injection=labels)


def load_input(path, format, signal, profile=None, dbc=None, frame_id=None, time_basis=None, dense=False):
    from .. import io as table_io
    if format in ('csv','json','candump'):
        with path.open(encoding='utf-8',newline='') as stream:
            options=json.loads(profile.read_text()) if profile else {}
            if time_basis is not None:options['time_basis']=time_basis
            samples=getattr(table_io,'load_'+format)(stream,**options)
        return from_samples(samples,signal,include_missing=dense),None,None
    if format in ('recording-json','annotated-csv'):
        from ..recorded_io import load_recording_json, load_annotated_csv
        with path.open(encoding='utf-8',newline='') as stream:recording=(load_recording_json if format=='recording-json' else load_annotated_csv)(stream)
    elif format=='xlsx':
        from ..pipeline import prepare_workbook
        from ..recording import DatasetProfile
        settings=json.loads(profile.read_text()) if profile else {}
        recording=prepare_workbook(path,profile=DatasetProfile(**settings))
    else:
        from ..can_recording import investigate_candump, CANConfig
        if dbc is None:raise ValueError('--dbc required for raw-can')
        if time_basis is None:raise ValueError('raw-can requires explicit --time-basis relative or unix')
        result=investigate_candump(path,dbc,config=CANConfig(time_basis=time_basis))
        recording=result.recording
    frames=frames_from_recording(recording)
    return (from_dbc_signal(recording,frame_id,signal) if frame_id is not None else from_recording(recording,signal)),frames or None,recording.metadata.get('can_definitions')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    exp=sub.add_parser('experiment');exp.add_argument('--count',type=int,default=10000)
    exp.add_argument('--kind',choices=['nominal','spike','drift','noise','frozen','missing'],default='spike')
    data=sub.add_parser('analyze');data.add_argument('input',type=Path)
    data.add_argument('--format',choices=['csv','json','candump','recording-json','annotated-csv','xlsx','raw-can'],required=True)
    data.add_argument('--signal',default='speed_kmh');data.add_argument('--profile',type=Path);data.add_argument('--dbc',type=Path)
    data.add_argument('--dense',action='store_true',help='explicitly treat canonical optional blanks as missing selected-signal measurements')
    data.add_argument('--time-basis',choices=['relative','unix'])
    data.add_argument('--frame-id',type=lambda value:int(value,0),help='direct raw CAN DBC signal ID')
    data.add_argument('--config',type=Path,help='SignalConfig JSON; explicit bounds/units responsibility')
    for p in (exp,data):p.add_argument('--output-prefix',type=Path,required=True)
    args=parser.parse_args()
    if args.command=='experiment':result=experiment(args.count,args.kind)
    else:
        series,frames,definitions=load_input(args.input,args.format,args.signal,args.profile,args.dbc,args.frame_id,args.time_basis,args.dense)
        from ..artifacts import file_hash
        series=replace(series,provenance={**series.provenance,'source_id':file_hash(args.input),
                       'source_name':args.input.name,'input_format':args.format})
        settings=json.loads(args.config.read_text()) if args.config else {}
        result=investigate(series,signal_config=SignalConfig(**settings),frames=frames,definitions=definitions)
    paths=[args.output_prefix.with_suffix('.json'),args.output_prefix.with_suffix('.csv')]
    if any(path.exists() for path in paths):raise FileExistsError('refusing to overwrite diagnostic outputs')
    paths[0].parent.mkdir(parents=True,exist_ok=True)
    for path,content in zip(paths,[report_json(result['report']),events_csv(result['report'])]):
        with path.open('x',encoding='utf-8',newline='') as output:output.write(content)
    from ..artifacts import format_size
    print(json.dumps({'outputs':[{ 'name':p.name,'size':format_size(p.stat().st_size)} for p in paths],
                      'evaluation':result['report']['evaluation']},indent=2))

if __name__=='__main__':main()
