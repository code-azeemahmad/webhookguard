"""Secrets in captured queries, bodies and answers are hidden by field name (ADR-038)."""

import json
import time
import unicodedata

import pytest

from app.common.logging import SENSITIVE_KEY_MARKERS
from app.modules.security.redaction import (
    _SECRET_FIELDS,
    plain_name,
    redact_body,
    redact_header,
    redact_query,
)

JSON = "application/json"
FORM = "application/x-www-form-urlencoded; charset=utf-8"
CHOSEN = frozenset(map(plain_name, ("taxId", "Größe", "x-customer")))


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "client_secret",
        "clientSecret",
        "accessToken",
        "accessKey",
        "APIKey",
        "api key",
        "privateKey",
        "private_key",
        "signingKey",
        "encryption_key",
        "passphrase",
        "cvv",
        "pin",
        "otp",
        "PWD",
        "tok\\u0065n",  # an escaped name is the same name
    ],
)
def test_secret_json_fields_are_hidden(name: str) -> None:
    assert redact_body(f'{{"{name}":"zz9","n":1}}', JSON) == f'{{"{name}":"[redacted]","n":1}}'


@pytest.mark.parametrize("name", [*SENSITIVE_KEY_MARKERS, *sorted(_SECRET_FIELDS)])
def test_the_quick_check_misses_no_secret_name(name: str) -> None:
    assert redact_body(f'{{"{name}":"zz9"}}', JSON) == f'{{"{name}":"[redacted]"}}'


@pytest.mark.parametrize(
    "body",
    [
        '{"id":"evt_1","key":"PROJ-1","public_key":"pk","author":"a","cvc_check":"pass"}',
        '{"shipping":"s","spin":"s","monkey":"m","description":"the password: x"}',
        '{"value":"password","n":[1,2.5e3,null]}',
        '{ "a" : "x" ,\n\t"b" : { } }',
        'plain text, 5" long',
        '"',
        '"\\',
        "",
        "[]",
    ],
)
def test_everything_else_is_shown_exactly_as_received(body: str) -> None:
    assert redact_body(body, JSON) == body


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        ('{"token" : 12.5 , "a":1}', '{"token" : "[redacted]" , "a":1}'),
        ('{"token":{"v":"zz9]}","w":[1]},"a":1}', '{"token":"[redacted]","a":1}'),
        ('{"tokens":["zz9",{"b":2}],"a":1}', '{"tokens":"[redacted]","a":1}'),
        ('{"token":"z\\"z9","a":1}', '{"token":"[redacted]","a":1}'),
        ('[{"b":{"token":"zz9"}},{"token":"zz9"}]', None),
        # Nothing to hide, and good to know when debugging.
        ('{"token":null,"has_password":true,"secret":false}', None),
    ],
)
def test_whole_json_values_are_hidden(body: str, shown: str | None) -> None:
    result = redact_body(body, JSON)

    json.loads(result)
    assert "zz9" not in result
    assert result == (shown or body.replace("zz9", "[redacted]"))


@pytest.mark.parametrize(
    "secret", ['"zz9"', '"z\\"zz9"', '{"a":["zz9"],"b":"zz9"}', '["zz9","zz9"]', "9999"]
)
def test_a_cut_anywhere_shows_no_part_of_a_secret(secret: str) -> None:
    body = f'{{"a":"b","token":{secret}'

    for end in range(len('{"a":"b","token":') + 1, len(body) + 1):
        shown = redact_body(body[:end], JSON)
        assert shown == '{"a":"b","token":"[redacted]"', body[:end]


@pytest.mark.parametrize("content_type", [None, "text/plain", FORM])
def test_json_is_recognised_whatever_its_declared_type(content_type: str | None) -> None:
    shown = redact_body(' {"password":"zz9","u":"a=1&b=2"}', content_type)

    assert shown == ' {"password":"[redacted]","u":"a=1&b=2"}'


def test_secret_form_fields_are_hidden() -> None:
    body = "user=a+b&pass%77ord=zz9&u%5Bapi_key%5D=zz9&token=&key=PROJ-1&password=zz9"

    assert redact_body(body, FORM) == (
        "user=a+b&pass%77ord=[redacted]&u%5Bapi_key%5D=[redacted]&token=&key=PROJ-1"
        "&password=[redacted]"
    )
    assert redact_body(body, "text/plain") == body


def test_nested_form_names_are_recognised() -> None:
    shown = redact_body("card%5Bcvc%5D=zz9&user[pin]=zz9&a[key]=1", FORM)

    assert shown == "card%5Bcvc%5D=[redacted]&user[pin]=[redacted]&a[key]=1"


def test_json_in_a_form_field_is_searched_too() -> None:
    """Slack sends its interactive messages like this."""
    shown = redact_body("payload=%7B%22token%22%3A%22zz9%22%7D&b=%7B%22n%22%3A+1%7D", FORM)

    assert shown == "payload=%7B%22token%22%3A%22%5Bredacted%5D%22%7D&b=%7B%22n%22%3A+1%7D"


@pytest.mark.parametrize(
    ("query", "shown"),
    [
        ("", ""),
        ("a=1&b", "a=1&b"),
        ("a=1&access_token=zz9&a=2", "a=1&access_token=[redacted]&a=2"),
        ("key=zz9&sig=zz9&code=zz9", "key=[redacted]&sig=[redacted]&code=[redacted]"),
        ("t%6Fken=zz9=zz9", "t%6Fken=[redacted]"),
        ("authKey=zz9&appSig=zz9", "authKey=[redacted]&appSig=[redacted]"),
        ("data[key]=zz9&user%5Bpin%5D=zz9", "data[key]=[redacted]&user%5Bpin%5D=[redacted]"),
        ("idempotency_key=1&zip_code=2", "idempotency_key=1&zip_code=2"),
        ("idempotencyKey=1&monkey=2", "idempotencyKey=1&monkey=2"),
    ],
)
def test_secret_query_parameters_are_hidden(query: str, shown: str) -> None:
    assert redact_query(query) == shown


@pytest.mark.parametrize("name", ["location", "Content-Location", "referer"])
def test_secrets_in_the_address_of_a_header_are_hidden(name: str) -> None:
    shown = redact_header(name, "https://a.example/cb?x=1&token=zz9#access_token=zz9&y=2")

    assert shown == "https://a.example/cb?x=1&token=[redacted]#access_token=[redacted]&y=2"


def test_credentials_in_the_address_of_a_header_are_hidden() -> None:
    shown = redact_header("location", "https://user:zz9@a.example/@b?x=a@b")

    assert shown == "https://[redacted]@a.example/@b?x=a@b"
    assert redact_header("location", "/path/a@b") == "/path/a@b"


@pytest.mark.parametrize(
    "body",
    [
        '"":0,' * 13_000,
        '"' * 65_536,
        "\\" * 65_536,
        '"\\' * 32_768,
        '{"token":' * 7_000,
        '{"token":[' + "[" * 65_000,
        '"a"' + " " * 65_000,
        '"token":' + " " * 65_000,
        '"taxId":[' * 7_000,
        '"\\u00e4":0,' * 6_500,
        "[" * 65_000 + "=1",
        "a[b]=1&" * 9_000,
    ],
)
def test_the_work_grows_only_with_the_size(body: str) -> None:
    started = time.perf_counter()
    redact_body(body, JSON, CHOSEN)
    redact_body(body, FORM, CHOSEN)

    assert time.perf_counter() - started < 2  # quadratic work would take many seconds


@pytest.mark.parametrize("name", ["taxId", "tax_id", "TAX-ID", "tax\\u0049d", "größe", "GRÖSSE"])
@pytest.mark.parametrize("value", ['"zz9"', "19", "true", "null", '{"a":["zz9"]}'])
def test_chosen_json_fields_are_hidden_whatever_they_hold(name: str, value: str) -> None:
    shown = redact_body(f'{{"{name}":{value},"n":1}}', JSON, CHOSEN)
    assert shown == f'{{"{name}":"[redacted]","n":1}}'


def test_chosen_names_match_whole_names_only() -> None:
    body = '{"taxIdType":"vat","tax":1,"note":"taxId"}'
    assert redact_body(body, JSON, CHOSEN) == body


def test_chosen_names_are_hidden_everywhere() -> None:
    assert redact_query("tax_id=9&a=1", CHOSEN) == "tax_id=[redacted]&a=1"
    assert redact_body("c[tax_id]=9&a=1", FORM, CHOSEN) == "c[tax_id]=[redacted]&a=1"
    assert "9" not in redact_body("payload=%7B%22taxId%22%3A9%7D", FORM, CHOSEN)
    assert redact_header("X-Customer", "zz9", CHOSEN) == "[redacted]"
    assert redact_header("location", "https://a.example/?tax_id=9", CHOSEN).endswith(
        "tax_id=[redacted]"
    )


def test_built_in_names_stay_hidden_with_chosen_ones() -> None:
    assert redact_body('{"password":"zz9"}', JSON, CHOSEN) == '{"password":"[redacted]"}'


@pytest.mark.parametrize(
    "name", ["taxId[0]", "taxId[]", "tax_id[a][b]", "c[tax_id][0]", "c%5Btax_id%5D"]
)
def test_everything_inside_a_chosen_form_field_is_hidden(name: str) -> None:
    assert redact_body(f"{name}=zz9&a=1", FORM, CHOSEN) == f"{name}=[redacted]&a=1"
    assert redact_query(f"{name}=zz9&a=1", CHOSEN) == f"{name}=[redacted]&a=1"


def test_chosen_names_are_found_in_every_spelling_of_their_letters() -> None:
    body = '{"Größe":"zz9"}'
    assert "zz9" not in redact_body(unicodedata.normalize("NFD", body), JSON, CHOSEN)
    as_latin = body.encode().decode("latin-1")  # how a body with an invalid byte is read
    assert "zz9" not in redact_body(as_latin, JSON, CHOSEN)
