"""Optional deterministic Isolation Forest. Labels are not part of this API."""
from dataclasses import dataclass, asdict
import time
import numpy as np
from .models import SignalSeries, mask_events
from .signals import SignalConfig, features


@dataclass(frozen=True)
class MLConfig:
    features: tuple[str, ...] = ('magnitude','rate','std','interarrival_s')
    seed: int = 42
    trees: int = 100
    max_training_rows: int = 10000
    threshold: float | None = None  # None: selected nominal training-score quantile
    nominal_quantile: float = 0.01

    def __post_init__(self):
        if not self.features or len(set(self.features)) != len(self.features) or any(k not in ('magnitude','rate','std','interarrival_s') for k in self.features):
            raise ValueError('select unique supported available features')
        if type(self.trees) is not int or not 1 <= self.trees <= 1000 or type(self.max_training_rows) is not int or self.max_training_rows < 10:
            raise ValueError('invalid model bounds')
        if type(self.seed) is not int or (self.threshold is not None and not np.isfinite(self.threshold)) or not 0 < self.nominal_quantile < .5:
            raise ValueError('seed integer and finite threshold required')


def fit_predict(nominal: SignalSeries, evaluation: SignalSeries, *,
                signal_config: SignalConfig = SignalConfig(), config: MLConfig = MLConfig()) -> dict:
    from sklearn import __version__
    from sklearn.ensemble import IsolationForest
    from sklearn.impute import SimpleImputer
    if nominal.signal != evaluation.signal or nominal.unit != evaluation.unit:
        raise ValueError('matching signal and unit required')
    # Both partition identity and temporal separation must be explicit. Independent
    # synthetic sources may restart clocks; same-source partitions may not overlap.
    same_source = nominal.provenance.get('source_id') == evaluation.provenance.get('source_id')
    if not nominal.provenance.get('source_id') or not evaluation.provenance.get('source_id'):
        raise ValueError('explicit training/evaluation source_id required')
    if same_source and (np.intersect1d(nominal.source_indices,evaluation.source_indices).size or
                        not len(nominal.values) or not len(evaluation.values) or
                        np.nanmax(nominal.timestamps_s) >= np.nanmin(evaluation.timestamps_s)):
        raise ValueError('training and evaluation overlap; split before extracting windows')
    if nominal.provenance.get('selection') != 'nominal' or nominal.provenance.get('modified'):
        raise ValueError('caller must explicitly select nominal training data')
    started = time.perf_counter()
    train_f = features(nominal, signal_config, robust=False)
    eval_f = features(evaluation, signal_config, robust=False)  # independent windows
    columns = list(config.features)
    X = np.column_stack([train_f[k] for k in columns]); Y = np.column_stack([eval_f[k] for k in columns])
    # Exclude warm-up and nonfinite magnitude/time from training. Never fit any
    # preprocessing on evaluation values. Missing optional features are imputed.
    eligible = np.isfinite(nominal.values) & np.isfinite(nominal.timestamps_s) & np.isfinite(train_f['std'])
    indices = np.flatnonzero(eligible)
    if len(indices) < 10: raise ValueError('at least ten eligible nominal feature rows required')
    if len(indices)>config.max_training_rows:
        indices = np.sort(np.random.default_rng(config.seed).choice(indices,config.max_training_rows,replace=False))
    if any(not np.isfinite(X[indices,j]).any() for j in range(X.shape[1])):
        raise ValueError('selected training feature entirely missing; remove it explicitly')
    feature_seconds = time.perf_counter()-started
    started = time.perf_counter()
    imputer = SimpleImputer(strategy='median')
    training = imputer.fit_transform(X[indices])
    model = IsolationForest(n_estimators=config.trees,random_state=config.seed,n_jobs=1,max_samples=min(256,len(training)),contamination='auto')
    model.fit(training)
    threshold=float(np.quantile(model.decision_function(training),config.nominal_quantile)) if config.threshold is None else config.threshold
    train_seconds = time.perf_counter()-started
    started = time.perf_counter(); scores = np.empty(len(Y))
    for start in range(0,len(Y),50000):
        scores[start:start+50000] = model.decision_function(imputer.transform(Y[start:start+50000]))
    inference_seconds = time.perf_counter()-started
    eligible_eval = np.isfinite(evaluation.values) & np.isfinite(evaluation.timestamps_s) & np.isfinite(eval_f['std'])
    mask = (scores < threshold) & eligible_eval
    scores[~eligible_eval] = np.nan
    return {'scores':scores,'mask':mask,'eligible_mask':eligible_eval,
        'events':mask_events(evaluation,mask,'isolation_forest','low_nominal_similarity',{'decision_function_below':threshold},scores),
        'metadata':{'library':'scikit-learn','library_version':__version__,'configuration':asdict(config),
                    'training_source':nominal.provenance,'evaluation_source':evaluation.provenance,
                    'decision_threshold':threshold,'threshold_source':'nominal training-score quantile (in-sample calibration)' if config.threshold is None else 'explicit configuration',
                    'training_rows':len(indices),'training_index_first':int(nominal.source_indices[indices[0]]),
                    'training_index_last':int(nominal.source_indices[indices[-1]]),'imputer_medians':imputer.statistics_.tolist(),
                    'window_policy':'partitions split before independent causal feature extraction; five-row warm-up excluded',
                    'feature_seconds':feature_seconds,'training_seconds':train_seconds,'inference_seconds':inference_seconds}}
