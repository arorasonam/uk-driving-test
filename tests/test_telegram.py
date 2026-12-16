import json
import pytest
import requests

from testflow.models import InputError
from testflow.telegram import TelegramNotifier, load_notifier
from testflow.excel import load_candidates, load_centres
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TOKEN='123456:'+'a'*30


class Session:
    def __init__(self,body=None,status=200,error=None):
        self.body=body if body is not None else {'ok':True,'result':{'message_id':42,'chat':{'id':12345}}}
        self.status,self.error,self.calls=status,error,[]

    def post(self,url,**kwargs):
        self.calls.append((url,kwargs))
        if self.error:
            raise self.error
        session=self
        class Response:
            status_code=session.status
            def json(self): return session.body
        return Response()


def candidate():
    centres=load_centres(ROOT/'input/Driving_Test_Centres.xlsx')
    return load_candidates(ROOT/'input/Driving_Test_Candidates.xlsx',centres,demo=True)[0]


def payment():
    return {'status':'PAYMENT_HANDOVER','selection':{
        'centre_name':'Brentwood (London)','starts_at_uk':'2027-04-27T08:20:00+00:00'}}


def test_notification_has_requested_fields_and_payment_handover_instruction():
    session=Session()
    notify=TelegramNotifier(TOKEN,'12345',session)
    profile=candidate()
    result=payment()
    assert notify(profile,result) is True
    text=session.calls[0][1]['json']['text']
    assert profile.licence_number.get_secret_value() in text
    assert f'{profile.title} {profile.first_names} {profile.surname}' in text
    assert 'Brentwood (London)' in text
    assert '📍 Centre: Brentwood (London)' in text
    assert '📅 Date: Tuesday 27 April 2027' in text and '⏰ Time: 9:20am BST' in text
    assert 'same browser session' in text and 'booking is not confirmed' in text
    assert result['telegram_message_id']==42
    assert session.calls[0][1]['json']['chat_id']=='12345'
    assert session.calls[0][1]['allow_redirects'] is False


@pytest.mark.parametrize('body,status',[
    ({'ok':False,'error_code':403,'description':'sensitive response'},403),
    ({'ok':True,'result':{'message_id':42,'chat':{'id':999}}},200),
    ({'ok':True,'result':{}},200)])
def test_unconfirmed_send_is_failure_without_retry_or_raw_response(body,status):
    session=Session(body,status)
    with pytest.raises(InputError) as error:
        TelegramNotifier(TOKEN,'12345',session)(candidate(),payment())
    assert len(session.calls)==1
    assert TOKEN not in str(error.value)
    assert 'sensitive response' not in str(error.value)


def test_timeout_is_redacted_and_not_retried():
    session=Session(error=requests.Timeout('https://api.telegram.org/bot'+TOKEN+'/sendMessage'))
    with pytest.raises(InputError) as error:
        TelegramNotifier(TOKEN,'12345',session)(candidate(),payment())
    assert TOKEN not in str(error.value)
    assert 'uncertain' in str(error.value)
    assert len(session.calls)==1


def test_candidate_stop_does_not_send_payment_notification():
    session=Session()
    result=payment();result['status']='CANDIDATE_DETAILS_COMPLETE'
    with pytest.raises(InputError):
        TelegramNotifier(TOKEN,'12345',session)(candidate(),result)
    assert session.calls==[]


def test_disabled_and_missing_config_preserve_no_notification_behavior(tmp_path):
    path=tmp_path/'telegram.json'
    assert load_notifier(path) is None
    path.write_text(json.dumps({'enabled':False}))
    assert load_notifier(path) is None
    path.write_text(json.dumps({'enabled':True,'bot_token':TOKEN,'chat_id':''}))
    with pytest.raises(InputError,match='chat_id'):
        load_notifier(path)
    path.write_text(json.dumps({'enabled':True,'bot_token':TOKEN,'chat_id':'12345'}))
    assert isinstance(load_notifier(path),TelegramNotifier)
