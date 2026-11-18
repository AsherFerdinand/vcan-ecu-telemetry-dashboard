"""Independent timing vectors, causal detectors, experimental separation and reports."""
from dataclasses import replace
import csv
import io
import json
import numpy as np
import pytest
from can_lab.intelligence.models import SignalSeries, Frame, DiagnosticEvent
from can_lab.intelligence.communication import communication_health, TimingConfig, estimate_periods, ecu_health
from can_lab.intelligence.signals import features, detect, SignalConfig, ordered_extrema
from can_lab.intelligence.scenarios import nominal_signal, Fault, inject_signal, inject_frames, nominal_can
from can_lab.intelligence.ml import fit_predict, MLConfig
from can_lab.intelligence.evaluation import metrics,evaluate
from can_lab.intelligence.reporting import report_json,events_csv
from can_lab.intelligence.investigation import investigate
from can_lab.intelligence.adapters import from_recording,from_samples,from_dbc_signal,frames_from_recording


def series(values, times=None, **kwargs):
    values=np.array(values,dtype=float)
    return SignalSeries(np.arange(len(values),dtype=float) if times is None else np.array(times,dtype=float),values,np.arange(len(values)),'test','V',None,{'source_id':'fixture'},**kwargs)


def frames(times, payload='0000',identifier=0x100):
    return [Frame(i,t,identifier,payload) for i,t in enumerate(times)]


def test_periodic_dbc_precedence_and_ecu_association():
    definition={'256':{'length':2,'cycle_time_ms':100,'transmitters':['Explicit ECU']}}
    result=communication_health(frames([0,.1,.2,.3]),definitions=definition,periods_s={256:.2})
    stat=result['statistics'][0]
    assert stat['frequency_hz']==pytest.approx(10)
    assert stat['interval_mean_s']==pytest.approx(.1)
    assert stat['interval_std_s']==pytest.approx(0,abs=1e-15)
    assert stat['rms_jitter_s']==pytest.approx(0,abs=1e-15)
    assert stat['period_reference']=='DBC cycle time' and not result['events']
    assert ecu_health(result,[])[0]['health']=='Normal'
    assert ecu_health(communication_health(frames([0,.1,.2]),periods_s={256:.1}),[])==[]


def test_timing_missing_burst_duplicate_reversal_dlc_unknown():
    rows=frames([0,.1,.5,.51,.51,.3]);rows[-1]=replace(rows[-1],payload_hex='00')
    rows.append(Frame(6,.7,0x333,'00'))
    result=communication_health(rows,definitions={'256':{'length':2}},periods_s={256:.1})
    kinds={e.kind for e in result['events']}
    assert {'missing_candidate','burst_candidate','duplicate_candidate','unresolved_interval','out_of_order','dlc_change','dlc_mismatch','unknown_identifier'}<=kinds
    assert result['statistics'][0]['frequency_hz'] is None
    assert next(e for e in result['events'] if e.kind=='missing_candidate').evidence['previous_source_index']==1


def test_irregular_timestamps_resolution_channels_and_no_implicit_period():
    result=communication_health(frames([0,.001,.003,.005]),config=TimingConfig(resolution_s=.01),periods_s={256:.001})
    assert result['statistics'][0]['health']=='Insufficient data'
    assert not any(e.kind=='missing_candidate' for e in result['events'])
    rows=frames([0,.1,.2])+[replace(r,channel='second',index=r.index+10) for r in frames([0,.2,.4])]
    result=communication_health(rows)
    assert len(result['statistics'])==2 and all(r['expected_period_s'] is None for r in result['statistics'])
    assert estimate_periods(frames([0,.1,.2,.6]))[256]==pytest.approx(.1)
    assert communication_health(frames([float('nan'),1]))['events'][0].kind=='invalid_timestamp'


@pytest.mark.parametrize('settings',[{'missing_factor':1},{'burst_factor':2},{'resolution_s':0},{'jitter_tolerance_s':float('nan')}])
def test_bad_timing_settings(settings):
    with pytest.raises(ValueError):TimingConfig(**settings)


def test_causal_features_hand_calculation_and_no_future_leakage():
    original=series([1,2,3,4,5,100,7,8])
    f=features(original,SignalConfig(window=5))
    assert f['mean'][5]==3 and f['std'][5]==pytest.approx(np.sqrt(2))
    assert f['median'][5]==3 and f['mad'][5]==1
    changed=series([1,2,3,4,5,-999,7,8])
    g=features(changed,SignalConfig(window=5))
    for key in ('mean','std','median','mad','q1','q3'):np.testing.assert_equal(f[key][:6],g[key][:6])


def test_reset_windows_on_clock_gap_and_duplicate():
    s=series(range(20),list(range(10))+list(range(30,40)))
    f=features(s,SignalConfig(gap_s=2))
    assert np.isnan(f['mean'][10:15]).all() and np.isnan(f['rate'][10])
    s=series([1,2,3],[0,0,-1]);d=detect(s)
    assert d['masks']['invalid_timestamp'].tolist()==[False,True,True]
    assert np.isnan(d['features']['rate']).all()


def test_spike_drift_missing_and_finite_invalid_evidence():
    s=series([10.]*20+[100]+[10]*5+[None,float('inf')])
    d=detect(s,SignalConfig(maximum=50,max_rate_per_s=20))
    assert d['engineering_mask'][20] and d['statistical_mask'][20]
    assert d['masks']['missing_or_invalid'][-2:].all()
    spike=next(e for e in d['events'] if e.kind=='above_maximum')
    assert spike.observed['maximum']==100 and spike.evidence['first_source_index']==20
    drift=series(np.arange(100)*.5)
    assert detect(drift,SignalConfig(maximum=20))['masks']['above_maximum'][41:].all()


def test_legitimate_steady_state_and_explicit_expected_variation():
    s=series([20]*20)
    assert not detect(s)['engineering_mask'].any()
    d=detect(s,SignalConfig(frozen_s=5,variation_expected=True))
    assert not d['masks']['frozen_candidate'][:5].any() and d['masks']['frozen_candidate'][5:].all()
    assert not detect(s)['statistical_mask'].any()


def test_frozen_no_accumulation_across_missing_and_jitter():
    s=series([1,1,1,np.nan,1,1,1,1])
    assert not detect(s,SignalConfig(frozen_s=4,variation_expected=True))['masks']['frozen_candidate'].any()
    s=series([0,.05,.1,.15,.2,.25])
    d=detect(s,SignalConfig(frozen_s=3,variation_expected=True,frozen_tolerance=.11))
    assert not d['masks']['frozen_candidate'].any()


def test_explicit_aligned_extrema_only():
    low=series([3,5]);high=series([4,4])
    assert ordered_extrema(low,high)[0].evidence['first_source_index']==1
    with pytest.raises(ValueError):ordered_extrema(low,replace(high,unit='mV'))
    with pytest.raises(ValueError):ordered_extrema(low,replace(high,timestamps_s=np.array([0.,2.])))


@pytest.mark.parametrize('kind',['missing','frozen','spike','drift','noise'])
def test_signal_fault_reproducibility_and_unchanged_original(kind):
    original=nominal_signal(100)
    before=original.values.copy()
    fault=Fault(kind,2,3,20,13,signal='speed_kmh')
    a,labels=inject_signal(original,[fault]);b,_=inject_signal(original,[fault])
    np.testing.assert_equal(a.values,b.values);np.testing.assert_equal(original.values,before)
    assert labels[0]['origin']=='synthetic injection' and 'labels' not in a.provenance
    assert not np.shares_memory(a.values,original.values)


@pytest.mark.parametrize('kind',['missing','delay','burst'])
def test_frame_injection_and_known_candidates(kind):
    original=frames(np.arange(30)*.1)
    modified,labels=inject_frames(original,[Fault(kind,1,.3,.35 if kind=='delay' else 2,frame_id=256)])
    assert len(original)==30 and labels[0]['signal'] is None
    kinds={e.kind for e in communication_health(modified,periods_s={256:.1})['events']}
    assert ('burst_candidate' if kind=='burst' else 'missing_candidate') in kinds


def test_existing_virtual_transport_reused():
    rows,experiment=nominal_can()
    assert len(rows)==len(experiment['events'])==1502
    assert rows[0].payload_hex==experiment['events'][0]['payload_hex']


@pytest.mark.parametrize('settings',[{'window':3},{'scale_floor':0},{'minimum':2,'maximum':1},{'frozen_s':-1}])
def test_signal_bad_config(settings):
    with pytest.raises(ValueError):SignalConfig(**settings)


def test_metrics_independent_counts_and_event_duplicate_policy():
    assert metrics(2,1,3,2)=={'tp':2,'fp':1,'tn':3,'fn':2,'precision':2/3,'recall':.5,'f1':4/7,'false_positive_rate':.25}
    s=series(range(10));mask=np.array([False,False,True,True,False,True,False,False,True,False])
    labels=[{'start_s':2,'end_s':6,'signal':'test'}]
    events=[DiagnosticEvent('rule','spike',t,t,'test',None,'Warning',1,0,{}) for t in (2,3,8)]
    result=evaluate(s,mask,events,labels)
    assert result['sample']['tp']==3 and result['sample']['fp']==1 and result['sample']['fn']==1
    assert result['event']['tp']==1 and result['event']['duplicate_alarms']==1 and result['event']['fp']==1
    assert result['event']['tn'] is None and result['event']['latencies_s']==[0]
    assert metrics(0,0,0,0)['precision'] is None


def test_overlapping_faults_and_target_filter():
    s=series(range(10));labels=[{'start_s':2,'end_s':5,'signal':'test'},{'start_s':4,'end_s':7,'signal':'test'}, {'start_s':8,'end_s':9,'signal':'other'}]
    result=evaluate(s,np.zeros(10,dtype=bool),[],labels)
    assert result['event']['fn']==1 and result['sample']['fn']==5


def test_ml_deterministic_training_imputer_and_no_overlap():
    nominal=nominal_signal(250,source_id='training')
    evaluation=nominal_signal(150,source_id='evaluation',phase=37)
    a=fit_predict(nominal,evaluation,config=MLConfig(trees=10))
    b=fit_predict(nominal,evaluation,config=MLConfig(trees=10))
    np.testing.assert_equal(a['scores'],b['scores'])
    assert len(a['metadata']['imputer_medians'])==4
    with pytest.raises(ValueError,match='overlap'):fit_predict(nominal,nominal,config=MLConfig(trees=10))
    with pytest.raises(ValueError,match='nominal'):fit_predict(replace(nominal,provenance={'source_id':'training'}),evaluation)
    modified,_=inject_signal(nominal,[Fault('spike',3,2,50,signal='speed_kmh')])
    with pytest.raises(ValueError,match='nominal'):fit_predict(modified,evaluation)


def test_ml_temporal_split_resets_windows_and_eval_cannot_change_fit():
    s=nominal_signal(300,source_id='same-source')
    train=s.subset(0,150);test=s.subset(150,300)
    a=fit_predict(train,test,config=MLConfig(trees=10))
    test=replace(test,values=test.values+10000)
    b=fit_predict(train,test,config=MLConfig(trees=10))
    assert a['metadata']['imputer_medians']==b['metadata']['imputer_medians']
    assert not a['eligible_mask'][:5].any()
    with pytest.raises(ValueError):fit_predict(s.subset(0,150),s.subset(100,200))


def test_report_schema_csv_json_and_unlabelled_no_accuracy():
    result=investigate(series([1]*10+[99]+[1]*10),signal_config=SignalConfig(maximum=10))
    report=result['report'];encoded=report_json(report)
    parsed=json.loads(encoded)
    assert parsed['schema_version']=='vcan-diagnostics-report-1' and parsed['evaluation']=={}
    rows=list(csv.DictReader(io.StringIO(events_csv(report))))
    assert len(rows)==len(parsed['events'])
    assert json.loads(rows[0]['evidence'])['first_source_index']==10
    assert 'NaN' not in encoded and 'Infinity' not in encoded


def test_common_universe_all_methods_and_label_independence():
    original=nominal_signal(250,source_id='eval');train=nominal_signal(250,source_id='train')
    modified,labels=inject_signal(original,[Fault('spike',10,1,100,signal='speed_kmh')])
    a=investigate(modified,nominal=train,ml_config=MLConfig(trees=10),labels=labels)
    b=investigate(modified,nominal=train,ml_config=MLConfig(trees=10),labels=[])
    for method in a['masks']:np.testing.assert_equal(a['masks'][method],b['masks'][method])
    assert {e['universe_rows'] for e in a['report']['evaluation'].values()}=={219}


def test_original_table_import_adapter_no_can_claim():
    from can_lab.io import load_csv
    samples=load_csv(io.StringIO('timestamp_s,speed_kmh\n0,36\n1,40\n'))
    s=from_samples(samples,'speed_kmh')
    assert s.frame_id is None and s.unit=='km/h'
    assert frames_from_recording(type('R',(),{'metadata':{}})())==[]


def test_dbc_signal_adapter_keeps_original_refs_and_transmitters():
    from pathlib import Path
    from can_lab.can_recording import investigate_candump
    result=investigate_candump(Path('tests/fixtures/raw_can/example.log'),Path('tests/fixtures/raw_can/example.dbc'))
    identifier=next(int(k) for k in result.definitions)
    name=next(iter(result.definitions[str(identifier)]['signals']))
    s=from_dbc_signal(result.recording,identifier,name)
    assert s.frame_id==identifier and len(s.values)>0
    assert 'cycle_time_ms' in result.definitions[str(identifier)]


def test_workbook_unknown_unit_and_missing_values_preserved():
    from can_lab.recording import Recording,Observation
    r=Recording({'signals':{'speed_kmh':{'source_column':'vhc_speed','unit_status':'unverified'}}},[
        Observation(2,None,{'vhc_speed':30},{'speed_kmh':None}),Observation(3,None,{'vhc_speed':None},{'speed_kmh':None})])
    s=from_recording(r,'speed_kmh')
    assert s.unit is None and s.values[0]==30 and np.isnan(s.values[1])
    assert np.isnan(s.timestamps_s).all()


def test_synthetic_frame_evaluation_uses_nominal_slots_and_actual_latency():
    from can_lab.intelligence.evaluation import evaluate_frame_scenarios
    original=frames(np.arange(30)*.1)
    modified,labels=inject_frames(original,[Fault('missing',1,.3,frame_id=256)])
    result=communication_health(modified,periods_s={256:.1})
    evaluation=evaluate_frame_scenarios(original,result,labels)['virtual/0x100']
    assert evaluation['sample']['tp']==3 and evaluation['sample']['fn']==0
    assert evaluation['sample']['fp']==0 and evaluation['event']['tp']==1
    assert evaluation['event']['mean_latency_s']==pytest.approx(.3)


def test_nominal_calibration_is_train_only_and_can_be_overridden():
    nominal=nominal_signal(200,source_id='nominal')
    test=nominal_signal(150,source_id='evaluation')
    a=fit_predict(nominal,test,config=MLConfig(trees=10))
    b=fit_predict(nominal,replace(test,values=test.values+999),config=MLConfig(trees=10))
    assert a['metadata']['decision_threshold']==b['metadata']['decision_threshold']
    c=fit_predict(nominal,test,config=MLConfig(trees=10,threshold=-.123))
    assert c['metadata']['decision_threshold']==-.123


def test_cli_existing_formats_and_refuses_overwrite(tmp_path,monkeypatch):
    from can_lab.intelligence.__main__ import main,load_input
    import sys
    from pathlib import Path
    prefix=tmp_path/'investigation'
    monkeypatch.setattr(sys,'argv',['diagnostics','analyze','tests/fixtures/synthetic.csv','--format','csv','--output-prefix',str(prefix)])
    main()
    report=json.loads(prefix.with_suffix('.json').read_text())
    assert report['provenance']['source_name']=='synthetic.csv' and len(report['provenance']['source_id'])==64
    with pytest.raises(FileExistsError):main()
    with pytest.raises(ValueError,match='time-basis'):
        load_input(Path('tests/fixtures/raw_can/example.log'),'raw-can','VehicleSpeed',dbc=Path('tests/fixtures/raw_can/example.dbc'),frame_id=0x120)


def test_recording_json_annotated_csv_and_profile_adapters(tmp_path):
    from pathlib import Path
    from can_lab.intelligence.__main__ import load_input
    from can_lab.recording import Recording,Observation
    from can_lab.recorded_io import export_recording_json,export_annotated_csv
    r=Recording({'schema':'can-lab-recording-1','signals':{'speed_kmh':{'unit_status':'user_declared','canonical_unit':'km/h'}}},[Observation(2,0,{}, {'speed_kmh':30}),Observation(3,1,{}, {'speed_kmh':40})])
    for name,exporter in [('recording-json',export_recording_json),('annotated-csv',export_annotated_csv)]:
        path=tmp_path/name
        with path.open('w') as stream:exporter(r,stream)
        s,frames,definitions=load_input(path,name,'speed_kmh')
        assert s.values.tolist()==[30,40] and s.unit=='km/h' and frames is None
    profile=tmp_path/'profile.json';profile.write_text(json.dumps({'columns':{'t':'timestamp_s','velocity':'speed_kmh'},'units':{'speed_kmh':'m/s'}}))
    data=tmp_path/'mapped.csv';data.write_text('t,velocity\n0,10\n')
    s,_,_=load_input(data,'csv','speed_kmh',profile=profile)
    assert s.values[0]==36


def test_sparse_optional_samples_are_not_missing_sensor_measurements():
    from can_lab.telemetry import TelemetrySample
    samples=[TelemetrySample(0,speed_kmh=30),TelemetrySample(0,battery_temperature_c=25),TelemetrySample(1,speed_kmh=31)]
    selected=from_samples(samples,'speed_kmh')
    assert selected.source_indices.tolist()==[0,2] and np.isfinite(selected.values).all()
    assert not detect(selected)['masks']['missing_or_invalid'].any()
    dense=from_samples(samples,'speed_kmh',include_missing=True)
    assert detect(dense)['masks']['missing_or_invalid'].tolist()==[False,True,False]


def test_ordered_extrema_integrated_into_report_and_rule_mask():
    low=series([3,5]);high=replace(series([4,4]),signal='maximum')
    result=investigate(low,paired_maximum=high)
    assert result['masks']['engineering'].tolist()==[False,True]
    assert any(e.kind=='inconsistent_extrema' for e in result['report']['events'])


def test_scalable_fixture_reuses_original_simulator_equation():
    from can_lab.simulator import synthetic_signals
    s=nominal_signal(1000,phase=37)
    assert [synthetic_signals(i+37)['speed_kmh'] for i in (0,1,100,300,999)]==s.values[[0,1,100,300,999]].tolist()


def test_empty_and_misaligned_input_fail_explicitly():
    with pytest.raises(ValueError,match='observation'):series([])
    with pytest.raises(ValueError,match='aligned'):series([1,2],[0])


@pytest.mark.parametrize('identifier,payload',[(0x800,'00'),(0x100,'0'),(0x100,'GG')])
def test_invalid_frame_evidence_rejected(identifier,payload):
    with pytest.raises(ValueError):Frame(0,0,identifier,payload)
