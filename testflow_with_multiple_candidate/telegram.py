"""Private-chat notifications. Never log tokens, URLs or API bodies."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import requests

from .models import InputError


class TelegramNotifier:
    def __init__(self, token, chat_id='', session=None):
        if not isinstance(token,str) or not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}',token):
            raise InputError('Invalid Telegram bot token; update the private Telegram configuration')
        if isinstance(chat_id, str):
            ids = [chat_id] if chat_id else []
        elif isinstance(chat_id, list):
            ids = list(chat_id)
        else:
            raise InputError('Telegram chat_ids must be a list of private-chat IDs as text')
        if len(ids)>20 or any(not isinstance(value,str) or not re.fullmatch(r'[1-9]\d*',value) for value in ids):
            raise InputError('Telegram chat_ids must contain up to 20 positive private-chat IDs as text, not phone numbers')
        if len(set(ids)) != len(ids):
            raise InputError('Telegram chat_ids must not contain duplicates')
        self._token,self._chat_ids=token,ids
        self._session=session or requests.Session()

    def api(self,method,payload):
        try:
            response=self._session.post('https://api.telegram.org/bot'+self._token+'/'+method,
                                        json=payload,timeout=20,allow_redirects=False)
            data=response.json()
        except Exception:
            raise InputError('Telegram request failed or timed out. Delivery is uncertain; check the recipient chat before retrying. No automatic retry was made.') from None
        if response.status_code!=200 or not isinstance(data,dict) or data.get('ok') is not True:
            code=data.get('error_code',response.status_code) if isinstance(data,dict) else response.status_code
            if type(code) is not int:
                code=response.status_code
            reason={400:'Check the private chat ID and press Start in the bot chat.',
                    401:'Check the bot token.',403:'The recipient must unblock the bot and press Start.',
                    429:'Telegram rate limit reached; no automatic retry was made.'}.get(code,'Telegram rejected the request; no automatic retry was made.')
            raise InputError('Telegram API error '+str(code)+'. '+reason)
        return data.get('result')

    def _send_one(self,text,chat_id):
        message=self.api('sendMessage',{'chat_id':chat_id,'text':text,'protect_content':True})
        chat=message.get('chat') if isinstance(message,dict) else None
        if (not isinstance(message,dict) or type(message.get('message_id')) is not int
                or not isinstance(chat,dict) or str(chat.get('id'))!=chat_id):
            raise InputError('Telegram did not confirm the message ID and expected recipient. Check the chat before retrying.')
        return message['message_id']

    def send(self,text,result=None):
        if not self._chat_ids:
            raise InputError('Telegram chat_id or chat_ids is missing; configure a recipient private chat first')
        deliveries=[]
        if result is not None:
            result['telegram_deliveries']=deliveries
        for index, chat_id in enumerate(self._chat_ids, 1):
            try:
                message_id=self._send_one(text,chat_id)
                deliveries.append({'recipient_index':index,'status':'accepted','message_id':message_id})
            except InputError as error:
                deliveries.append({'recipient_index':index,'status':'failed_or_uncertain','error':str(error)})
        failures=[entry for entry in deliveries if entry['status']!='accepted']
        if failures:
            indices=', '.join(str(entry['recipient_index']) for entry in failures)
            raise InputError(f'Telegram delivery failed or is uncertain for recipient position(s) {indices}. Check all recipient chats and the local report before retrying; no automatic retry was made.')
        return deliveries[0]['message_id'] if len(deliveries)==1 else deliveries

    def __call__(self,candidate,result):
        if result.get('status')!='PAYMENT_HANDOVER':
            raise InputError('Telegram payment notification requires the verified payment-page handover')
        selection=result.get('selection') or {}
        try:
            instant=datetime.fromisoformat(selection['starts_at_uk'])
            if instant.utcoffset() is None:
                raise ValueError
            local=instant.astimezone(ZoneInfo('Europe/London'))
            centre=selection['centre_name']
            if not centre:
                raise ValueError
        except (KeyError,TypeError,ValueError):
            raise InputError('Cannot send Telegram notification: selected centre/date/time is incomplete') from None
        name=' '.join([candidate.title,candidate.first_names,candidate.surname])
        demo = result.get('demo') is True
        heading = 'TEST ONLY — local demo, no real booking\n' if demo else 'Driving test: payment required\n'
        instruction = ('This is a local demo using fictional details. No payment or booking is required.' if demo else
                       'The payment page is open on the computer running the bot. '
                       'Please complete payment in that same browser session promptly. '
                       'Payment has not been made and the booking is not confirmed.')
        date_text = f'{local.strftime("%A")} {local.day} {local.strftime("%B %Y")}'
        hour = local.hour % 12 or 12
        time_text = f'{hour}:{local.minute:02d}{local.strftime("%p").lower()} {local.strftime("%Z")}'
        text=(heading + '\n' +
              f'📍 Centre: {centre}\n\n'
              f'🪪 Licence Number: {candidate.licence_number.get_secret_value()}\n\n'
              f'👤 Name: {name}\n\n'
              f'📅 Date: {date_text}\n\n'
              f'⏰ Time: {time_text} (UK)\n\n'
              + instruction)
        sent=self.send(text,result)
        if isinstance(sent,int):
            result['telegram_message_id']=sent
        result['notification_accepted_at_utc']=datetime.now(ZoneInfo('UTC')).isoformat()
        return True


def load_notifier(path,setup=False):
    path=Path(path)
    if not path.is_file():
        if setup:
            raise InputError('Create config/telegram.json from config/telegram.example.json first')
        return None
    try:
        config=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(config,dict) or not isinstance(config.get('enabled',False),bool):
            raise ValueError
    except (OSError,ValueError):
        raise InputError('Cannot read Telegram configuration; use a JSON object with enabled true or false') from None
    if not setup and not config.get('enabled',False):
        return None
    single=config.get('chat_id','')
    multiple=config.get('chat_ids',[])
    if single and multiple:
        raise InputError('Use either chat_id or chat_ids, not both')
    if not isinstance(multiple,list):
        raise InputError('Telegram chat_ids must be a list of private-chat IDs as text')
    notifier=TelegramNotifier(config.get('bot_token',''),multiple if multiple else single)
    if not setup and not notifier._chat_ids:
        raise InputError('Telegram chat_id or chat_ids is missing; configure the recipient private chat first')
    return notifier


def main(argv=None):
    parser=argparse.ArgumentParser(description='Set up Telegram private-chat recipients. Never prints the bot token.')
    parser.add_argument('--config',type=Path,default=Path(__file__).resolve().parents[1]/'config/telegram.json')
    actions=parser.add_mutually_exclusive_group(required=True)
    actions.add_argument('--show-chat-id',action='store_true')
    actions.add_argument('--test',action='store_true')
    args=parser.parse_args(argv)
    try:
        notifier=load_notifier(args.config,setup=True)
        if args.show_chat_id:
            updates=notifier.api('getUpdates',{'timeout':0,'allowed_updates':['message']})
            ids=sorted({str(update['message']['chat']['id']) for update in updates or []
                        if update.get('message',{}).get('chat',{}).get('type')=='private'})
            print('Private chat ID(s): '+', '.join(ids) if ids else 'No private chat found. The recipient must press Start, then run this command again.')
        else:
            notifier.send('Driving test bot notification test. No candidate data, booking or payment is involved.')
            print('Telegram accepted the test message for all configured recipients.')
        return 0
    except InputError as error:
        print(str(error))
        return 2


if __name__=='__main__':
    raise SystemExit(main())
