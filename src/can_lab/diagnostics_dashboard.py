"""Optional diagnostics workspace: computations only on explicit Run."""
from dataclasses import asdict
import json
import numpy as np
import pandas as pd
import altair as alt
import streamlit as st
from .intelligence.scenarios import nominal_signal, nominal_can, Fault, inject_signal, inject_frames
from .intelligence.signals import SignalConfig
from .intelligence.ml import MLConfig
from .intelligence.investigation import investigate
from .intelligence.adapters import from_recording, frames_from_recording, from_samples, from_dbc_signal
from .intelligence.reporting import report_json, events_csv, clean


def focus_event(index):
    result=st.session_state['_diagnostic_result'];event=result['report']['events'][index]
    t=result['series'].timestamps_s;finite=t[np.isfinite(t)]
    if len(finite) and event.start_s is not None and event.end_s is not None:
        st.session_state['diag_interval']=(float(np.clip(event.start_s-2,finite.min(),finite.max())),float(np.clip(event.end_s+2,finite.min(),finite.max())))
    if event.method in result['report']['methods']:st.session_state['diag_method']=event.method


def render_diagnostics():
    st.header('Intelligent CAN Diagnostics')
    st.caption('Configure → Detect → Inspect evidence → Evaluate. Candidate anomalies are not confirmed vehicle faults.')
    sources=['Synthetic signal experiment','Virtual CAN experiment','Canonical CSV / JSON']
    if '_can_investigation' in st.session_state:sources.append('Loaded raw CAN investigation')
    if '_ev_recording' in st.session_state:sources.append('Loaded EV workbook')
    source=st.selectbox('Diagnostic input',sources,key='diag_source')
    upload=st.file_uploader('Canonical telemetry CSV or JSON',type=['csv','json'],key='diag_upload') if source=='Canonical CSV / JSON' else None
    recording=None
    if source=='Loaded raw CAN investigation':recording=st.session_state['_can_investigation'].recording
    elif source=='Loaded EV workbook':recording=st.session_state['_ev_recording']
    with st.expander('Configure diagnostic investigation',expanded='_diagnostic_result' not in st.session_state):
        with st.form('diagnostic_configuration'):
            left,right=st.columns(2)
            with left:
                if recording and source=='Loaded raw CAN investigation':
                    choices=[(int(identifier),name) for identifier,definition in recording.metadata['can_definitions'].items() for name in definition['signals']]
                    selected_dbc=st.selectbox('CAN ID / DBC signal',choices,format_func=lambda pair:f'{hex(pair[0])} / {pair[1]}')
                    signal=selected_dbc[1]
                elif recording:
                    available=[name for name in recording.signals if any(row.values.get(name) is not None for row in recording.observations) or recording.metadata.get('signals',{}).get(name,{}).get('present')]
                    signal=st.selectbox('Signal',available or ['speed_kmh'])
                elif source=='Canonical CSV / JSON':
                    from .telemetry import CANONICAL_UNITS
                    signal=st.selectbox('Signal',list(CANONICAL_UNITS))
                else:signal='speed_kmh'
                count=st.number_input('Synthetic signal observations',min_value=100,max_value=100000,value=2000,step=100)
                kind=st.selectbox('Injected scenario',['nominal','spike','drift','noise','frozen','missing','delay','burst','multiple'])
                start=st.number_input('Injection start (s)',min_value=0.,value=4.)
                duration=st.number_input('Injection duration (s)',min_value=.001,value=1.)
                magnitude=st.number_input('Magnitude (signal unit / delay s / additional burst frames)',value=80.)
                seed=st.number_input('Random seed',min_value=0,value=42,step=1)
                target=st.selectbox('Target CAN ID (virtual experiment)',['0x100','0x200'])
            with right:
                limits=st.checkbox('Apply explicit engineering bounds',value=False)
                low=st.number_input('Minimum (selected signal unit)',value=0.)
                high=st.number_input('Maximum (selected signal unit)',value=110.)
                rate=st.number_input('Maximum absolute rate (unit/s; 0 disables)',min_value=0.,value=0.)
                window=st.slider('Causal rolling history (samples)',5,201,31,2)
                gap=st.number_input('Stale / session gap threshold (s)',min_value=.001,value=5.)
                variation=st.checkbox('Variation explicitly expected (enable frozen candidates)',value=False)
                frozen=st.number_input('Frozen duration (s)',min_value=.01,value=1.)
                use_ml=st.checkbox('Compare Isolation Forest',value=True,help='Synthetic training uses an independent nominal fixture. For imported data, explicitly declare a nominal prefix below.')
                dense=st.checkbox('Canonical input is dense for this signal (blanks are missing measurements)',value=False)
                prefix=st.number_input('Imported nominal training prefix (rows; 0 disables ML)',min_value=0,value=0,step=100)
                declared=st.checkbox('I have independently selected this imported prefix as nominal',value=False)
                calibrate=st.checkbox('Calibrate threshold on selected nominal training scores',value=True)
                threshold=st.number_input('Isolation Forest decision threshold',value=0.,step=.01,format='%.3f')
            run=st.form_submit_button('Run diagnostics',type='primary')
    if run:
        try:
            config=SignalConfig(minimum=low if limits else None,maximum=high if limits else None,
                max_rate_per_s=rate or None,window=window,gap_s=gap,frozen_s=frozen,variation_expected=variation)
            frames=None;definitions=None;periods=None;labels=None;nominal=None;original=None;injection=[];paired_maximum=None
            if source in ('Synthetic signal experiment','Virtual CAN experiment'):
                nominal=nominal_signal(min(count,10000),source_id='dashboard-independent-training',phase=37) if use_ml else None
                if source=='Virtual CAN experiment':
                    frames,experiment=nominal_can();nominal_frames=list(frames);periods={0x100:.01,0x200:.02}
                    from .codec import SyntheticCodec
                    from .can_recording import _definition
                    definitions={str(m.frame_id):_definition(m) for m in SyntheticCodec().database.messages}
                    if kind not in ('nominal','missing','delay','burst'):raise ValueError('Virtual CAN scenarios: nominal, missing, delay or burst. Use signal experiments for decoded faults.')
                    if kind!='nominal':frames,injection=inject_frames(frames,[Fault(kind,start,duration,magnitude,seed,frame_id=int(target,16))])
                    # Decode retained payloads; no fake signal change for a delayed frame.
                    import can
                    codec=SyntheticCodec();selected=[]
                    for frame in frames:
                        if frame.frame_id==0x100:
                            sample=codec.decode(can.Message(arbitration_id=frame.frame_id,data=bytes.fromhex(frame.payload_hex),is_extended_id=False,timestamp=frame.timestamp_s),time_basis='relative')
                            selected.append(sample)
                    from dataclasses import replace
                    series=replace(from_samples(selected,'speed_kmh'),frame_id=0x100)
                    nominal=None  # time scale differs from independent 100 ms signal fixture
                else:
                    if kind in ('delay','burst'):raise ValueError('Delay and burst require the Virtual CAN experiment.')
                    original=nominal_signal(count,source_id='dashboard-synthetic-evaluation')
                    faults=[] if kind=='nominal' else ([Fault('spike',start,duration,magnitude,seed,signal='speed_kmh'),Fault('noise',start+duration/2,duration,magnitude/4,seed,signal='speed_kmh')] if kind=='multiple' else [Fault(kind,start,duration,magnitude,seed,signal='speed_kmh')])
                    series,labels=inject_signal(original,faults);injection=labels
            elif recording:
                series=from_dbc_signal(recording,*selected_dbc) if source=='Loaded raw CAN investigation' else from_recording(recording,signal)
                frames=frames_from_recording(recording) or None
                definitions=recording.metadata.get('can_definitions')
                if source=='Loaded EV workbook' and signal in ('cell_voltage_min_v','cell_temperature_min_c'):
                    other=from_recording(recording,signal.replace('_min_','_max_'))
                    if series.unit is not None and series.unit==other.unit:paired_maximum=other
            else:
                if upload is None:raise ValueError('Upload canonical telemetry first.')
                import io
                from .io import load_csv,load_json
                samples=(load_csv if upload.name.lower().endswith('.csv') else load_json)(io.StringIO(upload.getvalue().decode('utf-8')))
                series=from_samples(samples,signal,include_missing=dense)
            if source not in ('Synthetic signal experiment','Virtual CAN experiment') and use_ml and prefix:
                if not declared or prefix<50 or prefix>=len(series.values)-50:raise ValueError('Select a nominal prefix and at least 50 training and evaluation rows.')
                nominal=series.subset(0,prefix);series=series.subset(prefix,len(series.values))
                if paired_maximum is not None:paired_maximum=paired_maximum.subset(prefix,len(paired_maximum.values))
                from dataclasses import replace
                nominal=replace(nominal,provenance={**nominal.provenance,'selection':'nominal'})
            with st.spinner('Extracting features and collecting evidence…'):
                result=investigate(series,signal_config=config,nominal=nominal,
                    ml_config=MLConfig(seed=seed,threshold=None if calibrate else threshold),labels=labels,frames=frames,
                    definitions=definitions,periods_s=periods,injection=injection,paired_maximum=paired_maximum)
            if source=='Virtual CAN experiment':
                from .intelligence.evaluation import evaluate_frame_scenarios
                result['report']['frame_slot_evaluation']=evaluate_frame_scenarios(nominal_frames,result['report']['communication'],injection)
            result['json_export']=report_json(result['report'])
            result['csv_export']=events_csv(result['report'])
            result['original']=original
            result['input_description']=source
            st.session_state['_diagnostic_result']=result
            st.rerun()
        except (ValueError,ImportError,KeyError,TypeError) as exc:
            st.error(str(exc));return
    result=st.session_state.get('_diagnostic_result')
    if result is None:
        st.info('Run a synthetic experiment, or first load a workbook / raw CAN recording in Vehicle Data. Computations run only when requested.')
        return
    report=result['report'];series=result['series'];events=clean(report['events'])
    time_status=series.provenance.get('recording_metadata',{}).get('time_interpretation_status')
    if time_status=='inferred_yearless_encoding':st.warning('Elapsed recording time uses inferred yearless timestamp encoding; calendar year and clock metadata remain unverified.')
    invalid_time=int((~np.isfinite(series.timestamps_s)).sum())
    if invalid_time:st.warning(f'{invalid_time:,} observations have invalid/unverified time. Time-axis plots omit these points; original source references are retained.')
    st.caption('Retained investigation: '+result['input_description']+' · changing controls requires Run diagnostics.')
    if series.unit is None:st.warning('Signal units are unverified. Values retain source scale; configured limits must use that same scale.')
    tabs=st.tabs(['Communication overview','Signal investigation','Diagnostic timeline','Fault laboratory','Method comparison'])
    with tabs[0]:
        communication=report['communication']
        if communication:
            st.dataframe(clean(communication['statistics']),hide_index=True,width='stretch')
            frequency=pd.DataFrame(communication['statistics'])
            st.bar_chart(frequency,x='frame_id',y='frequency_hz')
            st.dataframe(communication['ecus'],hide_index=True)
            st.caption('ECU associations only from DBC transmitters or explicit mapping. Warning concerns communication evidence, not hardware failure.')
        else:st.info('Decoded signal input: raw CAN timing and ECU attribution unavailable.')
    with tabs[1]:
        method=st.selectbox('Detection method',report['methods'],key='diag_method')
        st.caption(f"{series.signal} · {series.unit or 'unverified source scale'} · {hex(series.frame_id) if series.frame_id is not None else 'no CAN ID attribution'}")
        finite=series.timestamps_s[np.isfinite(series.timestamps_s)]
        if len(finite) and finite.min()<finite.max():
            interval=st.slider('Investigate interval (recorded seconds)',float(finite.min()),float(finite.max()),(float(finite.min()),float(finite.max())),key='diag_interval')
            selection=np.flatnonzero((series.timestamps_s>=interval[0])&(series.timestamps_s<=interval[1]))
        else:selection=np.arange(len(series.values));st.warning('Unverified/invalid time: row-index fallback; no elapsed duration assertion.')
        # Bounded interactive rendering; retain full data/masks for exports/evaluation.
        selection=selection[::max(1,int(np.ceil(len(selection)/5000)))]
        data=pd.DataFrame({'time_s':series.timestamps_s[selection],'source_index':series.source_indices[selection],
            'value':series.values[selection],'rolling_mean':result['features']['mean'][selection],
            'rolling_std':result['features']['std'][selection],'anomaly':result['masks'][method][selection]})
        axis='time_s' if len(finite) else 'source_index'
        # Split at invalid/reversed clocks and configured gaps; no cross-session lines.
        clock=pd.Series(series.timestamps_s)
        sessions=((clock.diff()<=0)|(clock.diff()>report['configuration']['signal_config']['gap_s'])|clock.isna()).cumsum().to_numpy()
        data['session']=sessions[selection]
        base=alt.Chart(data).encode(x=alt.X(axis+':Q',title='Recorded time (s)' if len(finite) else 'Original row index (fallback)'))
        chart=(base.mark_line().encode(y='value:Q',detail='session:N') if len(finite) else base.mark_point().encode(y='value:Q'))
        chart+=base.transform_filter(alt.datum.anomaly).mark_point(color='#f97316',size=45).encode(y='value:Q',tooltip=['source_index','value','time_s'])
        chart+=base.mark_line(color='#06b6d4',strokeDash=[5,3]).encode(y='rolling_mean:Q',detail='session:N')
        for bound in ('minimum','maximum'):
            value=report['configuration']['signal_config'][bound]
            if value is not None:chart+=alt.Chart(pd.DataFrame({'limit':[value]})).mark_rule(color='#ef4444').encode(y='limit:Q')
        st.altair_chart(chart.interactive(),width='stretch')
        st.caption('Cyan: causal rolling mean. Orange: candidate alarms. Plot bounded to 5,000 selected points; exported diagnostics use all observations.')
        st.line_chart(data,x=axis,y='rolling_std')
    with tabs[2]:
        st.dataframe(events,hide_index=True,width='stretch')
        if events:
            index=st.selectbox('Inspect diagnostic event',range(len(events)),format_func=lambda i:f"{i+1}: {events[i]['method']} / {events[i]['kind']} @ {events[i]['start_s']}",key='diag_event')
            st.json(events[index])
            st.button('Focus signal interval on this event',on_click=focus_event,args=(index,))
            st.caption('Source references address the original observation order. Focus sets the signal interval and method; open Signal investigation to inspect it.')
    with tabs[3]:
        st.json(report['injection'])
        original=result.get('original')
        if original is not None:
            step=max(1,len(series.values)//3000)
            st.line_chart(pd.DataFrame({'time_s':series.timestamps_s[::step],'nominal':original.values[::step],'modified':series.values[::step]}),x='time_s',y=['nominal','modified'])
        st.caption('Injections and ground truth are separate from detector inputs. Nominal means selected reference behaviour, not proven physical validity.')
    with tabs[4]:
        if report['evaluation']:
            st.dataframe([{'method':method,**result['sample']} for method,result in report['evaluation'].items()],hide_index=True)
            st.json(report['evaluation'])
        else:st.info('Unlabelled recording: no accuracy or precision/recall claim. Synthetic frame-slot evaluation, when present below, uses a separate explicitly scheduled universe.')
        if report.get('frame_slot_evaluation'):st.json(report['frame_slot_evaluation'])
        if report['ml']:st.json(report['ml'])
        st.json(report['timings'])
    a,b=st.columns(2)
    a.download_button('Download diagnostics JSON',result['json_export'],'vcan-diagnostics.json','application/json')
    b.download_button('Download event CSV',result['csv_export'],'vcan-diagnostic-events.csv','text/csv')
