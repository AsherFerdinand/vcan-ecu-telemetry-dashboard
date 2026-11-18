"""Causal features and explainable detectors, independent of simulation labels."""
from dataclasses import dataclass
import math
import time
import numpy as np
import pandas as pd
from .models import SignalSeries, mask_events


@dataclass(frozen=True)
class SignalConfig:
    minimum: float | None = None
    maximum: float | None = None
    max_rate_per_s: float | None = None
    window: int = 31
    z_threshold: float = 4.0
    mad_threshold: float = 6.0
    iqr_factor: float = 3.0
    scale_floor: float = 0.1  # signal unit; explicit noise floor avoids divide-by-zero
    gap_s: float = 5.0
    frozen_s: float | None = None
    variation_expected: bool = False
    frozen_tolerance: float = 0.0

    def __post_init__(self):
        if type(self.window) is not int or not 5 <= self.window <= 1001:
            raise ValueError('window must be 5–1001 samples')
        if any(v is not None and (isinstance(v, bool) or not math.isfinite(v))
               for k,v in vars(self).items() if k not in ('variation_expected','window')):
            raise ValueError('finite numeric settings required')
        for name in ('max_rate_per_s','z_threshold','mad_threshold','iqr_factor','scale_floor','gap_s','frozen_s'):
            if getattr(self,name) is not None and getattr(self,name) <= 0:
                raise ValueError(f'{name} must be positive')
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError('minimum exceeds maximum')
        if self.frozen_tolerance < 0 or type(self.variation_expected) is not bool:
            raise ValueError('invalid frozen settings')


def features(series: SignalSeries, config: SignalConfig = SignalConfig(), *, robust: bool = True) -> dict[str, np.ndarray]:
    """History excludes current sample. Reset history at clock/gap boundaries.

    All statistics require five valid prior measurements. Actual MAD is median
    |x - median(history)|, not a median of deviations from varying medians.
    """
    x = np.asarray(series.values, dtype=float)
    if not np.isfinite(x).all(): x = np.where(np.isfinite(x),x,np.nan)
    t = np.asarray(series.timestamps_s, dtype=float)
    n = len(x); dt = np.full(n, np.nan); rate = np.full(n, np.nan)
    if n > 1: dt[1:] = np.diff(t)
    valid_dt = np.isfinite(dt) & (dt > 0) & (dt <= config.gap_s)
    if n > 1:
        np.divide(np.diff(x), dt[1:], out=rate[1:], where=valid_dt[1:])
    result = {'magnitude': x, 'rate': rate, 'interarrival_s': np.where(valid_dt, dt, np.nan)}
    names = ['mean','std'] + (['median','mad','q1','q3'] if robust else [])
    for name in names: result[name] = np.full(n, np.nan)
    # Missing timestamps also break sessions; never sort away anomalies.
    starts = np.r_[0, np.flatnonzero(~valid_dt[1:])+1, n]
    for start, end in zip(starts[:-1], starts[1:]):
        history = pd.Series(x[start:end]).replace([np.inf, -np.inf], np.nan).shift(1)
        roll = history.rolling(config.window, min_periods=5)
        result['mean'][start:end] = roll.mean().to_numpy()
        result['std'][start:end] = roll.std(ddof=0).to_numpy()
        if robust:
            result['median'][start:end] = roll.median().to_numpy()
            result['q1'][start:end] = roll.quantile(.25).to_numpy()
            result['q3'][start:end] = roll.quantile(.75).to_numpy()
            # Bounded chunks keep robust temporary arrays independent of n.
            padded = np.r_[np.full(config.window-1, np.nan), history.to_numpy()]
            windows = np.lib.stride_tricks.sliding_window_view(padded, config.window)
            for offset in range(0, len(windows), 4096):
                w = windows[offset:offset+4096]; good = np.sum(np.isfinite(w), axis=1) >= 5
                if not good.any(): continue
                selected = w[good]
                med = np.nanmedian(selected, axis=1)
                dest = result['mad'][start+offset:start+offset+len(w)]
                dest[good] = np.nanmedian(np.abs(selected-med[:,None]), axis=1)
    result['z_score'] = (x-result['mean'])/np.maximum(result['std'], config.scale_floor)
    if robust:
        result['mad_score'] = np.abs(x-result['median'])/np.maximum(1.4826*result['mad'], config.scale_floor)
    return result


def detect(series: SignalSeries, config: SignalConfig = SignalConfig(), *,
           extracted: dict | None = None) -> dict:
    f = features(series, config) if extracted is None else extracted
    x = np.asarray(series.values); t = series.timestamps_s; n = len(x)
    started=time.perf_counter()
    rules = {'missing_or_invalid': ~np.isfinite(x)}
    if config.minimum is not None: rules['below_minimum'] = x < config.minimum
    if config.maximum is not None: rules['above_maximum'] = x > config.maximum
    if config.max_rate_per_s is not None: rules['rate'] = np.abs(f['rate']) > config.max_rate_per_s
    dt = np.r_[np.nan, np.diff(t)] if n else np.array([])
    rules['stale_or_gap'] = dt > config.gap_s
    rules['invalid_timestamp'] = ~np.isfinite(t) | (dt <= 0)
    frozen = np.zeros(n, dtype=bool)
    if config.variation_expected and config.frozen_s is not None:
        anchor = 0
        for i in range(1,n):
            if (not np.isfinite(x[i-1:i+1]).all() or not np.isfinite(dt[i]) or
                dt[i] <= 0 or dt[i] > config.gap_s or abs(x[i]-x[anchor]) > config.frozen_tolerance):
                anchor = i
            frozen[i] = np.isfinite(x[i]) and t[i]-t[anchor] >= config.frozen_s
    rules['frozen_candidate'] = frozen
    engineering_seconds=time.perf_counter()-started
    started=time.perf_counter()
    stats = {'z_score': np.abs(f['z_score']) > config.z_threshold,
             'mad': f['mad_score'] > config.mad_threshold,
             'iqr': (x < f['q1']-config.iqr_factor*np.maximum(f['q3']-f['q1'],config.scale_floor)) |
                    (x > f['q3']+config.iqr_factor*np.maximum(f['q3']-f['q1'],config.scale_floor))}
    statistical_seconds=time.perf_counter()-started
    events = []; event_seconds={}
    expectations = {'below_minimum': config.minimum, 'above_maximum': config.maximum,
                    'rate': {'max_abs_per_s':config.max_rate_per_s}, 'stale_or_gap':{'max_gap_s':config.gap_s},
                    'invalid_timestamp': 'finite strictly increasing timestamps within a signal',
                    'missing_or_invalid':'finite numeric measurement',
                    'frozen_candidate': {'duration_s':config.frozen_s, 'variation_expected':config.variation_expected},
                    'z_score':config.z_threshold, 'mad':config.mad_threshold,
                    'iqr':{'factor':config.iqr_factor, 'window':config.window}}
    for method, masks in [('engineering',rules), ('statistical',stats)]:
        started=time.perf_counter()
        for kind, mask in masks.items():
            evidence = f['rate'] if kind=='rate' else f['z_score'] if kind=='z_score' else f['mad_score'] if kind=='mad' else dt if kind in ('stale_or_gap','invalid_timestamp') else None
            events.extend(mask_events(series, mask, method, kind, expectations[kind], evidence))
            event_seconds[method]=time.perf_counter()-started
    return {'method_seconds':{'engineering_seconds':engineering_seconds+event_seconds['engineering'],
                              'statistical_seconds':statistical_seconds+event_seconds['statistical']},'events': events, 'engineering_mask': np.logical_or.reduce(list(rules.values())),
            'statistical_mask': np.logical_or.reduce(list(stats.values())), 'masks':{**rules,**stats}, 'features':f,
            'signal_statistics':{'samples':n,'finite':int(np.isfinite(x).sum()),
                'minimum':float(np.nanmin(x[np.isfinite(x)])) if np.isfinite(x).any() else None,
                'maximum':float(np.nanmax(x[np.isfinite(x)])) if np.isfinite(x).any() else None}}


def ordered_extrema(minimum: SignalSeries, maximum: SignalSeries) -> list:
    """Only an explicitly supplied simultaneous same-unit min/max relationship.

    No speed/RPM coupling, current polarity or guessed vehicle specification.
    """
    if minimum.unit is None or minimum.unit != maximum.unit or not np.array_equal(minimum.source_indices,maximum.source_indices) or not np.array_equal(minimum.timestamps_s,maximum.timestamps_s,equal_nan=True):
        raise ValueError('extrema require explicitly aligned same-unit measurements')
    return mask_events(minimum, minimum.values > maximum.values, 'engineering', 'inconsistent_extrema',
                       'minimum <= maximum for same observation')
