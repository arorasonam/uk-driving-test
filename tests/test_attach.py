from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from testflow.cli import attached_page, parser, validate_connect_url, main
from testflow.automation import WorkflowStop
from testflow.models import InputError


def test_parser_accepts_connect_url():
    args=parser().parse_args(['--mode','website','--connect-url','http://127.0.0.1:9222'])
    assert args.connect_url=='http://127.0.0.1:9222'


def test_learner_declaration_automation_requires_explicit_option():
    assert parser().parse_args([]).accept_learner_declaration is False
    args=parser().parse_args(['--mode','website','--accept-learner-declaration'])
    assert args.accept_learner_declaration is True
    assert main(['--accept-learner-declaration'])==2


def test_demo_wifi_network_requires_the_local_show_more_demo():
    assert main(['--demo-wifi-network', 'Saved network']) == 2
    assert main(['--mode', 'website', '--demo-show-more', '--demo-wifi-network', 'Saved network']) == 2


@pytest.mark.parametrize('url',[
    'https://127.0.0.1:9222','http://example.com:9222','http://127.0.0.1',
    'http://user:secret@127.0.0.1:9222','http://127.0.0.1:9222/json/version',
    'http://127.0.0.1:9222?x=1','http://127.0.0.1:invalid','http://127.0.0.1:0'])
def test_remote_or_malformed_endpoint_rejected(url):
    with pytest.raises(InputError): validate_connect_url(url)


def test_loopback_endpoint_allowed():
    validate_connect_url('http://127.0.0.1:9222')
    validate_connect_url('http://localhost:9222/')


def test_attach_selects_only_existing_application_tab():
    target=Mock(url='https://driverpracticaltest.dvsa.gov.uk/application?execution=e3s1')
    target.is_closed.return_value=False
    other=Mock(url='https://example.com/')
    other.is_closed.return_value=False
    browser=SimpleNamespace(contexts=[SimpleNamespace(pages=[other,target])])
    assert attached_page(browser) is target
    browser.contexts[0].pages.append(target)
    with pytest.raises(WorkflowStop,match='exactly one'):
        attached_page(browser)
