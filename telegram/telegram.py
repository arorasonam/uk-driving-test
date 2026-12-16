"""One fixed private-chat recipient. Never log tokens, URLs or API bodies."""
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
        if not isinstance(chat_id,str) or (chat_id and not re.fullmatch(r'[1-9]\d*',chat_id)):
            raise InputError('Telegram chat_id must be the positive private-chat ID as text, not a phone number')
        self._token,self._chat_id=token,chat_id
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

    def send(self,text):
        if not self._chat_id:
            raise InputError('Telegram chat_id is missing; configure the recipient private chat first')
        message=self.api('sendMessage',{'chat_id':self._chat_id,'text':text,'protect_content':True})
        if (not isinstance(message,dict) or type(message.get('message_id')) is not int
                or str(message.get('chat',{}).get('id'))!=self._chat_id):
            raise InputError('Telegram did not confirm the message ID and expected recipient. Check the chat before retrying.')
        return message['message_id']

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
        text=('Driving test: payment required\n'
              f'Licence Number: {candidate.licence_number.get_secret_value()}\n'
              f'Name: {name}\nPicked Centre: {centre}\n'
              f'Picked Date: {local.strftime("%d/%m/%Y")}\n'
              f'Picked Time: {local.strftime("%H:%M %Z")} (UK)\n\n'
              'The payment page is open on the computer running the bot. '
              'Please complete payment in that same browser session promptly. '
              'Payment has not been made and the booking is not confirmed.')
        result['telegram_message_id']=self.send(text)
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
    notifier=TelegramNotifier(config.get('bot_token',''),config.get('chat_id',''))
    if not setup and not notifier._chat_id:
        raise InputError('Telegram chat_id is missing; configure the recipient private chat first')
    return notifier


def main(argv=None):
    parser=argparse.ArgumentParser(description='Set up one Telegram private-chat recipient. Never prints the bot token.')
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
            print('Telegram accepted the test message for the configured recipient.')
        return 0
    except InputError as error:
        print(str(error))
        return 2


if __name__=='__main__':
    raise SystemExit(main())
