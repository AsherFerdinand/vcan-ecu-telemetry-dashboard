"""Shared headless orchestration. Detectors run before labels enter evaluation."""
from dataclasses import asdict
import time
import numpy as np
from .models import SignalSeries, mask_events
from .signals import SignalConfig, features, detect, ordered_extrema
from .ml import MLConfig, fit_predict
from .evaluation import evaluate
from .reporting import LIMITATIONS
from .communication import communication_health, TimingConfig, ecu_health


def investigate(series: SignalSeries, *, signal_config: SignalConfig = SignalConfig(),
                nominal: SignalSeries | None = None, ml_config: MLConfig = MLConfig(),
                labels: list[dict] | None = None, frames=None, definitions=None,
                periods_s=None, ecu_mapping=None, timing_config: TimingConfig = TimingConfig(),
                injection: list[dict] | None = None, paired_maximum: SignalSeries | None = None) -> dict:
    started=time.perf_counter(); f=features(series,signal_config)
    feature_seconds=time.perf_counter()-started
    started=time.perf_counter(); signal=detect(series,signal_config,extracted=f)
    rule_seconds=time.perf_counter()-started
    ml=fit_predict(nominal,series,signal_config=signal_config,config=ml_config) if nominal is not None else None
    masks={'engineering':signal['engineering_mask'],'statistical':signal['statistical_mask']}
    events=list(signal['events'])
    if paired_maximum is not None:
        events+=ordered_extrema(series,paired_maximum)
        masks['engineering'] |= series.values > paired_maximum.values
    if ml is not None:masks['isolation_forest']=ml['mask'];events+=ml['events']
    evaluation={}
    # Same sample universe for every method, excluding each partition's initial
    # rolling warm-up and invalid clock rows. Missing values remain evaluable.
    universe=np.isfinite(series.timestamps_s)&(np.arange(len(series.values))>=signal_config.window)
    if labels is not None:
        for method,mask in masks.items():
            matched=mask&universe
            grouped=mask_events(series,matched,method,'combined_alarm','configured method')
            evaluation[method]=evaluate(series,matched,grouped,labels,universe=universe)
    communication=communication_health(frames,definitions=definitions,periods_s=periods_s,
            ecu_mapping=ecu_mapping,config=timing_config) if frames is not None else None
    if communication:
        communication['ecus']=ecu_health(communication,events)
        events+=communication['events']
    report={'schema_version':'vcan-diagnostics-report-1','provenance':series.provenance,
        'configuration':{'signal':series.signal,'unit':series.unit,'frame_id':series.frame_id,
                         'paired_maximum_signal':paired_maximum.signal if paired_maximum else None,
                         'signal_config':asdict(signal_config),'timing_config':asdict(timing_config),
                         'periods_s':periods_s,'ecu_mapping':ecu_mapping},
        'methods':list(masks),'signal_statistics':signal['signal_statistics'],
        'events':events,'communication':communication,
        'injection':injection or [],'evaluation':evaluation,
        'ml':ml['metadata'] if ml else None,
        'timings':{'feature_seconds':feature_seconds,'engineering_and_statistical_seconds':rule_seconds,**signal['method_seconds']},
        'limitations':LIMITATIONS+(['Signal-only input: CAN communication analysis unavailable.'] if frames is None else [])}
    return {'report':report,'features':f,'masks':masks,'scores':ml['scores'] if ml else None,
            'series':series,'universe':universe}
