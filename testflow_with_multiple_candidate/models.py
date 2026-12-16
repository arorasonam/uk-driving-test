from datetime import date, datetime, time
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

TITLES = ['Mr', 'Mrs', 'Miss', 'Ms', 'Pastor', 'Captain', 'Lord', 'Lady', 'Dr', 'Mx', 'Rev', 'Sir']
SPECIAL_CODES = {
    'alternateNameGenderChange', 'heavilyPregnant', 'restrictingCondition', 'profoundlyDeaf',
    'hardOfHearing', 'dyslexia', 'epilepsy', 'missingLimb', 'paraplegia',
    'specialEducationalNeeds', 'nonRestrictingCondition',
}
WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


class InputError(ValueError):
    pass


def normalize(value):
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(value).casefold()).split())


def yes_no(value):
    if isinstance(value, bool):
        return value
    if str(value).strip().casefold() in ['yes', 'true', '1']:
        return True
    if str(value).strip().casefold() in ['no', 'false', '0']:
        return False
    raise ValueError('Choose Yes or No')


def split_list(value):
    if isinstance(value, list):
        return value
    return [part.strip() for part in str(value or '').split(';') if part.strip()]


class Centre(BaseModel):
    model_config = ConfigDict(frozen=True, extra='ignore', str_strip_whitespace=True)
    centre_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    centre_name: str = Field(min_length=1, max_length=100)
    postcode: str = ''
    dvsa_centre_id: str = ''
    priority: int = Field(ge=1, le=1001)
    enabled: bool

    @field_validator('enabled', mode='before')
    @classmethod
    def bool_fields(cls, value):
        return yes_no(value)

    @field_validator('postcode', 'dvsa_centre_id', mode='before')
    @classmethod
    def optional_text(cls, value):
        return str(value or '')


class Candidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra='forbid', str_strip_whitespace=True)
    candidate_id: str = Field(min_length=1, max_length=50, pattern=r'^[A-Za-z0-9_-]+$')
    enabled: bool
    licence_number: SecretStr = Field(repr=False)
    test_type: Literal['Car (manual and automatic)']
    extended_test: bool
    special_requirements: bool
    welsh_speaking_examiner: bool = False
    special_requirement_codes: list[str] = Field(default_factory=list, repr=False)
    instructor_reference: str = Field(default='', max_length=30, repr=False)
    title: str
    first_names: str = Field(min_length=1, max_length=50, repr=False)
    surname: str = Field(min_length=1, max_length=50, repr=False)
    address_line_1: str = Field(min_length=1, max_length=50, repr=False)
    address_line_2: str = Field(default='', max_length=50, repr=False)
    address_line_3: str = Field(default='', max_length=50, repr=False)
    town: str = Field(min_length=1, max_length=50, repr=False)
    county: str = Field(default='', max_length=50, repr=False)
    house_name_or_number: str = Field(default='', max_length=50, repr=False)
    postcode: str = Field(min_length=1, max_length=15, repr=False)
    email: str = Field(min_length=3, max_length=75, repr=False)
    phone_number: str = Field(min_length=7, max_length=20, repr=False)
    search_location: str = Field(default='', min_length=1, max_length=50, repr=False)
    centers: list[str] = Field(default_factory=list)
    preferred_centre_id: str = ''
    additional_centre_ids: list[str] = Field(default_factory=list)
    date_from: date
    date_to: date
    any_available_date: bool = False
    time_from: time = time(0, 0)
    time_to: time = time(23, 59, 59)
    allowed_weekdays: list[str] = Field(default_factory=list)
    selection_policy: Literal['centre_first', 'earliest'] = 'centre_first'

    @model_validator(mode='before')
    @classmethod
    def search_defaults(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            if 'centres' in value:
                if value.get('centers') and value.get('centres'):
                    raise ValueError('Use either centers or centres, not both')
                value['centers'] = value.pop('centres') or value.get('centers', '')
            if value.get('any_available_date') in (None, ''):
                value['any_available_date'] = False
            if not str(value.get('search_location') or '').strip():
                value['search_location'] = value.get('postcode', '')
            if not str(value.get('selection_policy') or '').strip():
                value['selection_policy'] = 'centre_first'
            if value.get('preferred_centre_id') is None:
                value['preferred_centre_id'] = ''
        return value

    @field_validator('enabled', 'extended_test', 'special_requirements', 'welsh_speaking_examiner', 'any_available_date', mode='before')
    @classmethod
    def bool_fields(cls, value):
        return yes_no(value)

    @field_validator('special_requirement_codes', 'additional_centre_ids', 'allowed_weekdays', mode='before')
    @classmethod
    def lists(cls, value):
        return split_list(value)

    @field_validator('centers', mode='before')
    @classmethod
    def centre_names(cls, value):
        if isinstance(value, list):
            return [str(name).strip() for name in value if str(name).strip()]
        return [name.strip() for name in str(value or '').split(',') if name.strip()]

    @field_validator('date_from', 'date_to', mode='before')
    @classmethod
    def dates(cls, value):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        return date.fromisoformat(str(value))

    @field_validator('time_from', 'time_to', mode='before')
    @classmethod
    def times(cls, value, info):
        if value is None or (isinstance(value, str) and not value.strip()):
            return time(0, 0) if info.field_name == 'time_from' else time(23, 59, 59)
        if isinstance(value, datetime):
            return value.time()
        if isinstance(value, time):
            return value
        if isinstance(value, (int, float)) and 0 <= value < 1:
            seconds = round(value * 86400)
            return time(seconds // 3600, (seconds % 3600) // 60, seconds % 60)
        return time.fromisoformat(str(value))

    @field_validator('licence_number')
    @classmethod
    def licence(cls, value):
        if not re.fullmatch(r'[A-Za-z0-9-]{5,30}', value.get_secret_value()):
            raise ValueError('Invalid licence format')
        return value

    @field_validator('title')
    @classmethod
    def titles(cls, value):
        if value not in TITLES:
            raise ValueError('Unsupported title')
        return value

    @field_validator('email')
    @classmethod
    def emails(cls, value):
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
            raise ValueError('Invalid email')
        return value

    @field_validator('phone_number')
    @classmethod
    def phones(cls, value):
        if not re.fullmatch(r'[+0-9() -]+', value) or len(re.sub(r'\D', '', value)) < 7:
            raise ValueError('Invalid phone')
        return value

    @model_validator(mode='after')
    def consistency(self):
        if self.date_to < self.date_from or self.time_to < self.time_from:
            raise ValueError('Date/time bounds must be ordered')
        if len(set(self.allowed_weekdays)) != len(self.allowed_weekdays) or not set(self.allowed_weekdays) <= set(WEEKDAYS):
            raise ValueError('Invalid weekdays')
        keys = self.centre_ids
        if len(keys) > 20 or len(set(keys)) != len(keys):
            raise ValueError('Use at most 20 distinct centres')
        if not set(self.special_requirement_codes) <= SPECIAL_CODES:
            raise ValueError('Unsupported special requirement code')
        if len(set(self.special_requirement_codes)) != len(self.special_requirement_codes):
            raise ValueError('Duplicate special requirement code')
        has_requirements = bool(self.special_requirement_codes or self.welsh_speaking_examiner)
        if self.special_requirements != has_requirements:
            raise ValueError('Special requirement choices are inconsistent')
        return self

    @property
    def centre_ids(self):
        return ([self.preferred_centre_id] if self.preferred_centre_id else []) + self.additional_centre_ids

    def accepts(self, instant):
        from zoneinfo import ZoneInfo
        local = instant.astimezone(ZoneInfo('Europe/London'))
        return (self.accepts_date(local.date())
                and self.time_from <= local.time().replace(tzinfo=None) <= self.time_to
                and (not self.allowed_weekdays or WEEKDAYS[local.weekday()] in self.allowed_weekdays))

    def accepts_date(self, day):
        return self.date_from <= day <= self.date_to
