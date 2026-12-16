from pathlib import Path
from zipfile import ZipFile
from openpyxl import load_workbook
from pydantic import ValidationError
from .models import Candidate, Centre, InputError, yes_no


def rows(path, sheet_name, required):
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != '.xlsx' or path.stat().st_size > 5 * 1024 * 1024:
        raise InputError(f'{sheet_name}: provide an .xlsx file up to 5 MB')
    try:
        with ZipFile(path) as zipped:
            if sum(entry.file_size for entry in zipped.infolist()) > 30 * 1024 * 1024:
                raise InputError(f'{sheet_name}: expanded workbook exceeds 30 MB')
        workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            if sheet_name not in workbook.sheetnames:
                raise InputError(f'Missing worksheet: {sheet_name}')
            sheet = workbook[sheet_name]
            if (sheet.max_row or 0) > 1001 or (sheet.max_column or 0) > 60:
                raise InputError(f'{sheet_name}: use at most 1000 records and 60 columns')
            # Some standards-compliant exporters omit <dimension>; bound iteration explicitly.
            iterator = sheet.iter_rows(max_row=1002, max_col=61)
            header = [str(cell.value or '').strip() for cell in next(iterator)]
            while header and not header[-1]:
                header.pop()
            if len(set(header)) != len(header) or not required <= set(header):
                raise InputError(f'{sheet_name}: missing or duplicate headers')
            result = []
            for number, cells in enumerate(iterator, 2):
                if number > 1001 and any(cell.value is not None for cell in cells):
                    raise InputError(f'{sheet_name}: use at most 1000 records')
                if any(cell.value is not None for cell in cells[len(header):]):
                    raise InputError(f'{sheet_name} row {number}: data outside the header columns')
                values = [cell.value for cell in cells[:len(header)]]
                if all(value is None or value == '' for value in values):
                    continue
                if any(cell.data_type == 'f' for cell in cells[:len(header)]):
                    raise InputError(f'{sheet_name} row {number}: formulas are not allowed in input records')
                result.append((number, dict(zip(header, values))))
            return result
        finally:
            workbook.close()
    except InputError:
        raise
    except Exception:
        raise InputError(f'{sheet_name}: workbook could not be read') from None


def validate_record(model, row, label):
    cleaned = {key: ('' if value is None else value) for key, value in row.items()}
    try:
        return model.model_validate(cleaned)
    except ValidationError as error:
        entries=error.errors(include_input=False,include_url=False)
        fields = sorted({'.'.join(str(x) for x in entry['loc']) or 'record consistency' for entry in entries})
        reasons='; '.join(f'{".".join(str(x) for x in entry["loc"]) or "record consistency"}: {entry["msg"]}' for entry in entries)
        raise InputError(f'{label}: invalid fields: {", ".join(fields)}. {reasons}') from None


def load_centres(path):
    data = rows(path, 'Centres', {'centre_id', 'centre_name', 'priority', 'enabled'})
    centres = {}
    for number, row in data:
        centre = validate_record(Centre, row, f'Centres row {number}')
        if centre.centre_id in centres:
            raise InputError(f'Centres row {number}: duplicate centre_id')
        centres[centre.centre_id] = centre
    if not centres:
        raise InputError('Centre registry is empty')
    return centres


def load_candidates(path, centres, demo=False, candidate_id=None, *, demo_show_more=False):
    data = rows(path, 'Candidates', {name for name, field in Candidate.model_fields.items() if field.is_required()})
    if demo:
        # Explicit isolated demonstration. No saved candidate or real workbook is modified.
        if not data:
            raise InputError('A template row is needed to demonstrate the workbook mapping')
        row = dict(data[0][1])
        row.update(candidate_id='DEMO-001', enabled='Yes', licence_number='DEMO-LICENCE-01',
                   title='Mx', first_names='Alex', surname='Example', address_line_1='10 Example Road',
                   address_line_2='', address_line_3='', town='Example Town', county='', house_name_or_number='',
                   postcode='DEMO 1', email='alex.example@example.com', phone_number='07700 900123',
                   extended_test='No', special_requirements='No', welsh_speaking_examiner='No',
                   special_requirement_codes='', instructor_reference='', search_location='Brentwood',
                   preferred_centre_id='gb-brentwood-london', additional_centre_ids='',
                   centers='',
                   date_from='2027-04-27', date_to='2027-04-27', time_from='09:00', time_to='10:00',
                   allowed_weekdays='Tue', selection_policy='centre_first')
        if demo_show_more:
            row.update(search_location='Hornchurch', preferred_centre_id='gb-hornchurch-london',
                       additional_centre_ids=['gb-goodmayes-london', 'gb-erith-london', 'gb-wanstead-london',
                                              'gb-belvedere-london', 'gb-loughton-london', 'gb-chingford-london',
                                              'gb-brentwood-london'])
        data = [(2, row)]
    selected, identities, licences = [], set(), set()
    for number, row in data:
        try:
            enabled = yes_no(row.get('enabled'))
        except ValueError:
            raise InputError(f'Candidates row {number}: enabled must be Yes or No') from None
        if not enabled:
            continue
        candidate = validate_record(Candidate, row, f'Candidates row {number}')
        key = candidate.licence_number.get_secret_value().upper()
        if candidate.candidate_id.casefold() in identities or key in licences:
            raise InputError(f'Candidates row {number}: duplicate enabled candidate or licence')
        identities.add(candidate.candidate_id.casefold())
        licences.add(key)
        if any(centre_id not in centres or not centres[centre_id].enabled for centre_id in candidate.centre_ids):
            raise InputError(f'Candidates row {number}: unknown or disabled centre key')
        if not candidate_id or candidate.candidate_id == candidate_id:
            selected.append(candidate)
    if not selected:
        raise InputError('No matching enabled candidates. Complete a row and set enabled=Yes, or use --demo for fictional local testing.')
    return selected
