"""Sheet-order queue with explicit notification-gated completion."""
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from openpyxl import load_workbook

from .excel import rows, validate_record
from .models import Candidate, InputError, normalize, yes_no
from .sheets import google_dates

STATES = {'Pending', 'In Progress', 'Completed', 'Failed'}
SUCCESS = {'CANDIDATE_DETAILS_COMPLETE', 'PAYMENT_HANDOVER'}
SELECTION_COLUMNS = ('selected_centre', 'selected_date', 'selected_time_uk')
OUTPUT_COLUMNS = {'status', 'error', *SELECTION_COLUMNS}


def status_of(row):
    value = str(next((v for k,v in row.items() if k.casefold()=='status'), '') or '').strip()
    if not value:
        return 'Pending'
    return next((s for s in STATES if s.casefold()==value.casefold()), value)


def input_values(row):
    return {k:v for k,v in row.items() if k.casefold() not in OUTPUT_COLUMNS}


def has_input(row):
    return any(v not in ('',None) for v in input_values(row).values())


@dataclass
class QueueItem:
    number: int
    raw: dict = field(repr=False)

    def candidate(self, centres):
        row=google_dates(input_values(self.raw))
        row.setdefault('candidate_id',f'ROW-{self.number}')
        row.setdefault('enabled','Yes')
        if any(isinstance(v,str) and v.startswith('=') for v in row.values()):
            raise InputError(f'Candidates row {self.number}: formulas are not allowed in input records')
        # Candidate names now define the entire preference list; ignore legacy keys.
        row['preferred_centre_id']=''
        row['additional_centre_ids']=''
        candidate=validate_record(Candidate,row,f'Candidates row {self.number}')
        if not candidate.centers:
            raise InputError(f'Candidates row {self.number}: centers is required; enter centre names in priority order, separated by commas')
        if len(candidate.centers)>20:
            raise InputError(f'Candidates row {self.number}: use at most 20 centres')
        resolved=centre_records([(self.number, {'centre_name': name}) for name in candidate.centers], centres)
        if any(not centre.enabled for centre in resolved.values()):
            raise InputError(f'Candidates row {self.number}: a centre is disabled in the local reference')
        candidate=candidate.model_copy(update={'preferred_centre_id':'', 'additional_centre_ids':list(resolved)})
        if any(key not in centres or not centres[key].enabled for key in candidate.centre_ids):
            raise InputError(f'Candidates row {self.number}: unknown or disabled centre key')
        return candidate


class StatusQueue:
    def __init__(self, table):
        self.table=table

    def prepare(self):
        headers, records=self.table.read()
        lowered=[h.casefold() for h in headers]
        if len(lowered)!=len(set(lowered)):
            raise InputError('Candidates has duplicate headers differing only by case')
        cells=[]
        for name in ('Status','Error',*SELECTION_COLUMNS):
            if name.casefold() not in lowered:
                headers.append(name)
                lowered.append(name.casefold())
                cells.append((1,len(headers),name))
        status_column=lowered.index('status')+1
        for number,row in records:
            if has_input(row) and not str(next((v for k,v in row.items() if k.casefold()=='status'),'') or '').strip():
                cells.append((number,status_column,'Pending'))
        self.table.write_cells(cells)

    def pending(self):
        _,records=self.table.read()
        result=[]
        for number,row in records:
            if not has_input(row) or status_of(row)!='Pending':
                continue
            # Keep malformed enabled values in the queue so row validation can record the error.
            try:
                if 'enabled' in row and not yes_no(row['enabled']):
                    continue
            except ValueError:
                pass
            result.append(QueueItem(number,row))
        return result

    def locate(self,item):
        headers,records=self.table.read()
        licence=str(item.raw.get('licence_number','')).strip().upper()
        if licence:
            matching=[(n,r) for n,r in records if str(r.get('licence_number','')).strip().upper()==licence]
        else:
            matching=[(n,r) for n,r in records if n==item.number]
        if len(matching)!=1:
            raise InputError(f'Candidates row {item.number}: licence is missing, duplicated, or moved ambiguously; no status written')
        number,row=matching[0]
        if input_values(row)!=input_values(item.raw):
            raise InputError(f'Candidates row {item.number}: inputs changed since selection; reload before processing')
        return headers,number,row

    def update(self,item,status,error='',expected='In Progress',clear_selection=False):
        if status not in STATES:
            raise InputError('Unsupported queue status')
        headers,number,row=self.locate(item)
        if status_of(row)!=expected:
            raise InputError(f'Candidates row {item.number}: status changed; refusing to overwrite another run')
        lowered=[h.casefold() for h in headers]
        if 'status' not in lowered or 'error' not in lowered:
            raise InputError('Queue status columns are missing; prepare the queue before running')
        cells=[(number,lowered.index('status')+1,status),
               (number,lowered.index('error')+1,str(error)[:4000])]
        if clear_selection:
            cells.extend((number,lowered.index(name)+1,'') for name in SELECTION_COLUMNS)
        self.table.write_cells(cells)

    def claim(self,item):
        self.update(item,'In Progress','',expected='Pending',clear_selection=True)

    def record_selection(self,item,selection):
        headers,number,row=self.locate(item)
        if status_of(row)!='In Progress':
            raise InputError(f'Candidates row {item.number}: status changed; no selection written')
        try:
            instant=datetime.fromisoformat(selection['starts_at_uk'])
            if instant.utcoffset() is None:
                raise ValueError('Missing timezone')
            local=instant.astimezone(ZoneInfo('Europe/London'))
            values=(selection['centre_name'],local.date().isoformat(),local.strftime('%H:%M'))
        except (KeyError,ValueError,TypeError):
            raise InputError('Selected appointment is missing a valid centre or timezone-aware date/time') from None
        lowered=[h.casefold() for h in headers]
        self.table.write_cells([(number,lowered.index(name)+1,value) for name,value in zip(SELECTION_COLUMNS,values)])

    def fail_validation(self,item,error):
        headers,records=self.table.read()
        current=next((r for n,r in records if n==item.number),None)
        if current is None or input_values(current)!=input_values(item.raw) or status_of(current)!='Pending':
            raise InputError(f'Candidates row {item.number}: row changed during validation; no status overwritten')
        lowered=[h.casefold() for h in headers]
        self.table.write_cells([(item.number,lowered.index('status')+1,'Failed'),
                                (item.number,lowered.index('error')+1,str(error)[:4000])])


class LocalTable:
    def __init__(self,path):
        self.path=Path(path)

    def read(self):
        records=rows(self.path,'Candidates',{'licence_number'})
        workbook=load_workbook(self.path,read_only=True,keep_links=False)
        try:
            headers=[str(c.value or '').strip() for c in next(workbook['Candidates'].iter_rows(max_row=1,max_col=60))]
            while headers and not headers[-1]:
                headers.pop()
            return headers,records
        finally:
            workbook.close()

    def write_cells(self,cells):
        if not cells:
            return
        signature=self.path.stat().st_mtime_ns
        workbook=load_workbook(self.path,keep_links=False)
        temporary=None
        try:
            sheet=workbook['Candidates']
            for row,column,value in cells:
                cell=sheet.cell(row,column)
                cell.value=value
                cell.data_type='s'  # Error text must never become an Excel formula.
            with NamedTemporaryFile(dir=self.path.parent,suffix='.xlsx',delete=False) as file:
                temporary=Path(file.name)
            workbook.save(temporary)
            if self.path.stat().st_mtime_ns!=signature:
                raise InputError('Candidate workbook changed while saving status; reload before continuing')
            os.replace(temporary,self.path)
        finally:
            workbook.close()
            if temporary:
                temporary.unlink(missing_ok=True)


def centre_records(records, registry):
    """Accept the supplied name-only list, enriching exact names from the local registry."""
    from .models import Centre
    index={normalize(c.centre_name):c for c in registry.values()}
    import re
    short_names={}
    for centre in registry.values():
        base=normalize(re.sub(r'\s*\([^)]*\)\s*$','',centre.centre_name))
        short_names.setdefault(base,[]).append(centre)
    result={}
    for number,row in records:
        row = dict(row)
        priority_keys = [key for key in row if key.casefold() == 'priority']
        if len(priority_keys) > 1:
            raise InputError(f'Centres row {number}: duplicate Priority columns')
        priority_present = bool(priority_keys)
        raw_priority = row.pop(priority_keys[0]) if priority_present else None
        if priority_present and raw_priority is not None and str(raw_priority).strip():
            try:
                if isinstance(raw_priority, bool) or float(raw_priority) != int(float(raw_priority)):
                    raise ValueError
                priority = int(float(raw_priority))
                if not 1 <= priority <= 1000:
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                raise InputError(f'Centres row {number}: Priority must be a whole number from 1 to 1000, or blank') from None
        else:
            priority = 1001
        if not str(row.get('centre_name','')).strip():
            raise InputError(f'Centres row {number}: centre_name is required')
        if 'centre_id' in row:
            row['priority'] = priority if priority_present else 1001
            centre=validate_record(Centre,row,f'Centres row {number}')
        else:
            centre=index.get(normalize(row['centre_name']))
            if centre is None:
                matches=short_names.get(normalize(row['centre_name']),[])
                if len(matches)==1:
                    centre=matches[0]
            if centre is None:
                raise InputError(f'Centres row {number}: name has no verified match in the local centre registry')
            if priority_present:
                centre=centre.model_copy(update={'priority': priority})
        if centre.centre_id in result:
            raise InputError(f'Centres row {number}: duplicate centre')
        result[centre.centre_id]=centre
    if not result:
        raise InputError('Centre registry is empty')
    return result


def run_queue(queue, centres, runner, store, notify=None, limit=None, runner_accepts_handover=False, continue_only_no_match=False):
    """One worker per sheet. Sheets API updates are not distributed atomic claims."""
    results=[]
    pending=queue.pending()
    _,all_records=queue.table.read()
    from collections import Counter
    counts=Counter(str(row.get('licence_number','')).strip().upper() for _,row in all_records if has_input(row))
    for item in pending[:limit]:
        try:
            licence=str(item.raw.get('licence_number','')).strip().upper()
            if licence and counts[licence]>1:
                raise InputError(f'Candidates row {item.number}: duplicate licence in the sheet; keep one row per licence')
            candidate=item.candidate(centres)
        except InputError as error:
            # Invalid pending data must not block later valid rows or open a browser.
            queue.fail_validation(item,str(error))
            results.append({'status':'INPUT_ERROR','queue_status':'Failed','error':str(error)})
            continue
        run_id=store.acquire(candidate)
        claimed=False
        try:
            queue.claim(item)
            claimed=True
            handover_done=False

            def handover(result):
                nonlocal handover_done
                if handover_done:
                    return
                if result.get('status') not in SUCCESS:
                    raise InputError('Payment/candidate handover was not reached; no notification sent')
                handover_done=True
                result['queue_status']='In Progress'
                if result.get('selection'):
                    queue.record_selection(item,result['selection'])
                    result['selection_written']=True
                if notify is None or result['status']!='PAYMENT_HANDOVER':
                    # Form fill success is not notification success or a confirmed booking.
                    result['queue_status']='In Progress'
                    result['notification_pending']=True
                    print(f'[{candidate.candidate_id}] Payment notification pending; status remains In Progress.',flush=True)
                else:
                    try:
                        delivered=notify(candidate,result)
                        if delivered is not True:
                            raise InputError('Telegram did not confirm notification delivery')
                    except Exception as error:
                        message=safe_error(error,candidate)
                        queue.update(item,'Failed',message)
                        result.update(queue_status='Failed',error=message,notification_sent=False)
                    else:
                        result['notification_sent']=True
                        queue.update(item,'Completed','')
                        result.update(queue_status='Completed',notification_sent=True)

            try:
                result=runner(candidate,run_id,handover) if runner_accepts_handover else runner(candidate,run_id)
            except Exception as error:
                message=safe_error(error,candidate)
                queue.update(item,'Failed',message)
                results.append({'status':'FAILED','queue_status':'Failed','error':message})
                if continue_only_no_match:
                    break
                continue
            if not handover_done and result['status'] in SUCCESS:
                handover(result)
            elif not handover_done:
                if result.get('selection'):
                    queue.record_selection(item,result['selection'])
                    result['selection_written']=True
                message=result.get('error') or f'{result["status"]}: workflow did not reach the candidate-details stopping point'
                queue.update(item,'Failed',message)
                result['queue_status']='Failed'
            results.append(result)
            store.event(run_id,result['queue_status'],result.get('error') or ('Awaiting Telegram notification' if result.get('notification_pending') else 'Queue status updated'))
            if continue_only_no_match and result['status'] not in ('NO_MATCH', 'ALREADY_BOOKED'):
                print('Queue paused: inspect the current browser and result before continuing.', flush=True)
                break
        except BaseException as error:
            if claimed:
                message='The operator interrupted the run.' if isinstance(error,KeyboardInterrupt) else safe_error(error,candidate)
                try:
                    queue.update(item,'Failed',message)
                except Exception:
                    print(f'[{candidate.candidate_id}] Status write failed; inspect the local report and sheet before resetting this row.',flush=True)
            raise
        finally:
            store.release(run_id)
    return results


def safe_error(error,candidate=None):
    message=str(error).strip() or type(error).__name__
    if candidate:
        fields=['licence_number','first_names','surname','address_line_1','address_line_2','address_line_3',
                'town','county','house_name_or_number','postcode','email','phone_number','instructor_reference']
        values=[]
        for key in fields:
            value=getattr(candidate,key,'')
            value=value.get_secret_value() if hasattr(value,'get_secret_value') else str(value)
            if value:
                values.append(value)
        import re
        for value in sorted(values,key=len,reverse=True):
            message=re.sub(re.escape(value),'[redacted]',message,flags=re.IGNORECASE)
    # Browser logs after the call-log marker contain DOM extracts and filled values.
    message=message.split('Call log:')[0].strip()
    return f'{type(error).__name__}: {message}'[:4000]
