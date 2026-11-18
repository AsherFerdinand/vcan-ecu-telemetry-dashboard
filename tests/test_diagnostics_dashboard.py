"""Integration with native navigation, retained computations and source adapters."""
from pathlib import Path
from streamlit.testing.v1 import AppTest

DASHBOARD=Path(__file__).parents[1]/'src/can_lab/dashboard.py'


def app():
    result=AppTest.from_file(str(DASHBOARD),default_timeout=30).run()
    result.button_group(key='workbench_page').set_value('Diagnostics').run()
    return result


def test_diagnostics_synthetic_run_and_retained_configuration():
    result=app()
    assert not result.exception and any('Intelligent CAN' in h.value for h in result.header)
    result.button(key='FormSubmitter:diagnostic_configuration-Run diagnostics').click().run()
    assert not result.exception and not result.error
    report=result.session_state['_diagnostic_result']['report']
    assert set(report['methods'])=={'engineering','statistical','isolation_forest'}
    assert len(report['evaluation'])==3
    result.selectbox(key='diag_method').select('engineering').run()
    assert not result.exception
    assert result.session_state['_diagnostic_result']['report']['ml']['training_seconds']==report['ml']['training_seconds']


def test_loaded_can_diagnostic_signal_and_communication():
    result=app()
    from can_lab.can_recording import investigate_candump
    recording=investigate_candump(Path('tests/fixtures/raw_can/example.log'),Path('tests/fixtures/raw_can/example.dbc'))
    result.session_state['_can_investigation']=recording
    result.run()
    result.selectbox(key='diag_source').select('Loaded raw CAN investigation').run()
    result.button(key='FormSubmitter:diagnostic_configuration-Run diagnostics').click().run()
    assert not result.exception and not result.error
    report=result.session_state['_diagnostic_result']['report']
    assert report['communication']['statistics'] and report['evaluation']=={}
    assert report['provenance']['origin'].startswith('original DBC signal')


def test_virtual_can_burst_workspace():
    result=app()
    result.selectbox(key='diag_source').select('Virtual CAN experiment').run()
    # Form selectors identified by their stable visible label.
    next(s for s in result.selectbox if s.label=='Injected scenario').select('burst')
    next(n for n in result.number_input if n.label.startswith('Magnitude')).set_value(2)
    result.button(key='FormSubmitter:diagnostic_configuration-Run diagnostics').click().run()
    assert not result.exception and not result.error
    report=result.session_state['_diagnostic_result']['report']
    assert any(e.kind=='burst_candidate' for e in report['events'])
    assert report['evaluation']=={}  # decoded faults are not frame-slot labels
