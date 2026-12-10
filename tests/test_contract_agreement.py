"""Pin the hand-written DSP code against the bundled OpenAPI contract.

``mc_server.tier1`` and ``mc_server.tier2`` write a few facts in Python that the
bundled contracts (``src/mc_server/tier1/openapi.yaml`` and the full
``src/mc_server/tier2/openapi.yaml``) also declare: which DSP error
document ``@type`` an operation produces, which media types each catalogue
policy can select, and which ``(kind, status)`` pairs a protocol error can
carry. The hand-written code stays, but these tests make it verifiable: they
fail if the code and the contract are ever allowed to drift apart.
"""

import ast
from pathlib import Path
from typing import get_args

import pytest
from httk.core import Dataset, DatasetDistribution
from httk.serve.http.openapi import OpenAPIContract
from starlette.testclient import TestClient

import mc_server.tier1
import mc_server.tier2
from mc_server.anonymous_session import AnonymousSessions
from mc_server.publications import MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier0 import DCAT_AP_MEDIA_TYPE
from mc_server.tier1 import DSP_CONTEXT, CatalogService, Tier1Config
from mc_server.tier1.errors import DspProtocolError, ErrorKind, error_kind
from mc_server.tier1.validation import tier1_contract
from mc_server.tier2 import MCDSPProvider, create_dsp_app
from mc_server.tier2.validation import mcdsp_contract

_EXPECTED_FULLY_SKIPPED = 1
"""Measured count of `DspProtocolError(...)` calls under `src/mc_server/tier1/` and
`src/mc_server/tier2/` whose status argument is not itself a literal int, so neither
part of the pair can be checked against the contract. The one such call site is
`authentication_failed`, whose 400 or 401 comes from the authenticator's challenge;
the gate admits only those two, and both are declared on every negotiation and
transfer operation (pinned by the declared-status count above). Pinned exactly so a newly
introduced fully-unchecked call site is caught."""


def _config(**changes: object) -> Tier1Config:
    """Build valid global service configuration."""
    values: dict[str, object] = {
        "public_base_url": "https://provider.example",
        "dsp_mount": "/connector",
        "service_id": "https://provider.example/services/one",
        "service_title": "Data download one",
        "participant_id": "https://provider.example/participant",
        "catalog_id": "https://provider.example/catalog",
        "catalog_title": "A catalogue",
        "catalog_description": "A useful catalogue",
    }
    values.update(changes)
    return Tier1Config(**values)  # type: ignore[arg-type]


def _schema_kind(schema_id: str) -> str:
    """Derive the DSP area implied by a bundled error schema's ``$id``.

    Every bundled DSP error schema is published under a path segment naming
    its area, e.g. ``.../catalog/catalog-error-schema.json``. That segment is
    exactly one of the ``ErrorKind`` values used throughout the DSP code.
    """
    return schema_id.split("/")[-2]


def test_static_error_kinds_match_every_contract_declared_error_schema() -> None:
    """The static `error_kind` returns exactly the kind named by each operation's declared
    error schema, and the static `ErrorKind` values are exactly the declared error areas.
    """
    contract = mcdsp_contract()
    schema_kinds: set[str] = set()
    assertions = 0
    for operation in contract.operations:
        for status, contracts in operation.responses.items():
            if status < 400:
                continue
            for _media_type, schema_id in contracts:
                if schema_id is None:
                    continue
                kind = _schema_kind(schema_id)
                schema_kinds.add(kind)
                assert error_kind(operation.operation_id) == kind, (
                    f"{operation.operation_id} status {status} declares a {kind!r} error schema "
                    f"but error_kind returns {error_kind(operation.operation_id)!r}"
                )
                assertions += 1
    # Exhaustiveness: the contract must not reference an error schema kind that this
    # test never checked. If a fourth kind is ever added, this assertion breaks and
    # forces the mapping (and this test) to be extended, rather than silently
    # covering only a subset of the kinds that exist.
    assert schema_kinds == {"catalog", "negotiation", "transfer"} == set(get_args(ErrorKind.__value__))
    # 43 upstream-style statuses, the 413 declared on each of the 11 operations with a request body, and
    # the 429 declared on the 3 operations that store a process or schedule an automatic callback.
    assert assertions == 57  # non-trivial and exact: pins the contract's declared error-status count too

    # version_discovery declares NO error response at all, so no DSP error document is ever
    # emitted for it: GET /.well-known/dspace-version takes no body and no parameters, so the
    # adapter can never raise an OpenAPIRequestError for it and schema_error() is never called
    # with operation_id="version_discovery". The static classification assigns it the
    # documented "catalog" area it belongs to. Pinned so an error response added to version_discovery, or a
    # changed fallback, forces this test to be revisited.
    version_discovery = contract.operation("version_discovery")
    declared_error_statuses = [status for status in version_discovery.responses if status >= 400]
    assert declared_error_statuses == []
    assert error_kind("version_discovery") == "catalog"


def test_every_negotiation_and_transfer_operation_declares_the_uniform_404() -> None:
    """Every process operation can answer the uniform not-found error, so it must declare 404."""
    contract = mcdsp_contract()
    process_operations = [
        operation for operation in contract.operations if error_kind(operation.operation_id) != "catalog"
    ]
    assert len(process_operations) == 12
    for operation in process_operations:
        [(media_type, schema_id)] = operation.response_contracts(404)
        assert media_type == "application/json"
        assert schema_id is not None
        assert _schema_kind(schema_id) == error_kind(operation.operation_id)


def test_exactly_the_operations_that_store_or_schedule_declare_429_with_retry_after() -> None:
    """A connector limit answers 429 with ``Retry-After`` only where a process is stored or a callback scheduled.

    These are the two creation operations (process limits and the first automatic
    callback) and the agreement verification (the finalization callback). No other
    operation schedules an automatic callback, so none other may answer 429; the
    Tier 1 contract declares none.
    """
    assert not any(operation.response_contracts(429) for operation in tier1_contract().operations)
    contract = mcdsp_contract()
    declaring = {operation.operation_id for operation in contract.operations if operation.response_contracts(429)}
    assert declaring == {"negotiation_request", "agreement_verification", "transfer_request"}
    for operation_id in declaring:
        contracts = contract.operation(operation_id).response_contracts(429)
        assert [(media, _schema_kind(schema)) for media, schema in contracts if schema is not None] == [
            ("application/json", error_kind(operation_id))
        ]
    document = contract.document()
    responses = document["components"]["responses"]
    for name in ("NegotiationTooManyRequests", "TransferTooManyRequests"):
        assert responses[name]["headers"] == {"Retry-After": {"$ref": "#/components/headers/RetryAfter"}}
    retry_after = document["components"]["headers"]["RetryAfter"]
    assert retry_after["required"] is True
    assert retry_after["schema"] == {"type": "integer", "minimum": 0}


@pytest.mark.parametrize("contract", [tier1_contract(), mcdsp_contract()], ids=["tier1", "tier2"])
def test_catalogue_media_types_and_406_are_declared_by_the_contract(contract: OpenAPIContract) -> None:
    """Every media type `select_catalogue_representation` can return is declared, and so is 406."""
    operation = contract.operation("catalog_request")
    negotiating = CatalogService(_config(dcat_ap_content_negotiation=True), publications=())

    plain = negotiating.select_catalogue_representation("application/json")
    alternate = negotiating.select_catalogue_representation(DCAT_AP_MEDIA_TYPE)
    assert plain.media_type == "application/json"
    assert alternate.media_type == DCAT_AP_MEDIA_TYPE

    declared_media_types = {media_type for media_type, _schema_id in operation.success_contracts}
    assert plain.media_type in declared_media_types
    assert alternate.media_type in declared_media_types

    with pytest.raises(DspProtocolError):
        CatalogService(_config(), publications=()).select_catalogue_representation(DCAT_AP_MEDIA_TYPE)
    assert operation.response_contracts(406) != ()


def test_success_status_is_declared_and_enforced_at_http_level() -> None:
    """The contract's per-operation success status is the sole source of the 2xx code
    since `_success_status()` was deleted; pin the whole derived mapping, and prove one
    201 actually reaches an HTTP client through the composed app.
    """
    contract = mcdsp_contract()
    success_statuses = {operation.operation_id: operation.success_status for operation in contract.operations}
    # Written out in full rather than derived from the contract's own operation ids:
    # a mapping built from `success_statuses`' keys can only check the values, so it
    # could not detect an operation being added, removed, or swapped for another.
    assert success_statuses == {
        "version_discovery": 200,
        "catalog_request": 200,
        "dataset_request": 200,
        "negotiation_state": 200,
        "negotiation_request": 201,
        "negotiation_counter_request": 200,
        "negotiation_event": 200,
        "agreement_verification": 200,
        "negotiation_termination": 200,
        "transfer_state": 200,
        "transfer_request": 201,
        "transfer_start": 200,
        "transfer_suspension": 200,
        "transfer_completion": 200,
        "transfer_termination": 200,
    }

    publication = MCDSPDatasetPublication(
        Dataset(
            "https://provider.example/datasets/one",
            "One",
            "One dataset",
            "https://provider.example/participants/one",
            "Provider",
            (DatasetDistribution(access_url="https://provider.example/files/one.json"),),
        ),
        license="http://creativecommons.org/licenses/by/4.0/",
    )
    sessions = AnonymousSessions()
    provider = MCDSPProvider(
        _config(),
        tier1_config=_config(
            dsp_mount="/connector/tier1",
            service_id="https://provider.example/services/tier1",
            catalog_id="https://provider.example/catalog-tier1",
        ),
        authenticator=sessions,
        publications=(MCDSPPublicationRecord(dataset=publication),),
    )
    offer = {
        "@id": publication.offer_id,
        "@type": "Offer",
        "target": publication.dataset.id,
        "permission": [{"action": "use"}],
    }
    with TestClient(create_dsp_app(provider)) as client:
        response = client.post(
            "/2025-1/negotiations/request",
            json={
                "@context": [DSP_CONTEXT],
                "@type": "ContractRequestMessage",
                "consumerPid": "consumer",
                "callbackAddress": "https://consumer.example/callback",
                "offer": offer,
            },
            headers={"Authorization": f"Bearer {sessions.issue()}"},
        )
    assert response.status_code == 201


def _package_source_files() -> tuple[Path, ...]:
    """Return every Python module bundled in the ``mc_server.tier1`` and ``mc_server.tier2`` packages."""
    paths: list[Path] = []
    for package in (mc_server.tier1, mc_server.tier2):
        assert package.__file__ is not None
        paths.extend(Path(package.__file__).parent.rglob("*.py"))
    return tuple(sorted(paths))


def _literal_argument[T](node: ast.Call, position: int, keyword: str, kind: type[T]) -> T | None:
    """Read one call argument positionally or by keyword when it is a literal.

    :param node: The call being inspected.
    :param position: Positional index the argument may occupy.
    :param keyword: Keyword name the argument may be passed under instead.
    :param kind: Python type the literal must have.
    :return: The literal value, or ``None`` when it is absent or not a literal.
    """
    if len(node.args) > position:
        argument = node.args[position]
    else:
        argument = next((item.value for item in node.keywords if item.arg == keyword), None)
    if isinstance(argument, ast.Constant) and isinstance(argument.value, kind):
        return argument.value
    return None


def _protocol_error_calls(source: str) -> tuple[list[tuple[str, int]], list[int], int]:
    """Statically collect ``DspProtocolError(...)`` call argument shapes.

    A call is fully checkable when both its ``kind`` and ``status_code``
    arguments are literal constants: it contributes a ``(kind, status)`` pair.
    A call whose status is a literal int but whose ``kind`` is not (e.g. a
    ``kind`` variable) is still partially checkable: its status is collected
    separately so the caller can confirm that status is at least one the
    contract declares somewhere. Only a call whose status argument is itself
    not a literal int is fully skipped, since neither part of the pair can be
    checked against the contract.

    Both arguments are read positionally or by keyword, so a call written as
    ``DspProtocolError(kind="catalog", status_code=400, ...)`` is checked
    exactly like the positional form rather than counted as unchecked.

    :param source: Python source to scan.
    :return: Literal ``(kind, status)`` pairs, statuses from calls with a
        literal status but a non-literal kind, and a count of calls fully
        skipped because even the status argument was not a literal int.
    """
    tree = ast.parse(source)
    pairs: list[tuple[str, int]] = []
    status_only: list[int] = []
    fully_skipped = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        else:
            continue
        if name != "DspProtocolError":
            continue
        kind = _literal_argument(node, 0, "kind", str)
        status = _literal_argument(node, 1, "status_code", int)
        if status is None:
            fully_skipped += 1
        elif kind is None:
            status_only.append(status)
        else:
            pairs.append((kind, status))
    return pairs, status_only, fully_skipped


def test_every_raisable_protocol_error_pair_is_declared() -> None:
    """Every statically-literal `DspProtocolError(kind, status, ...)` pair anywhere under
    `src/mc_server/tier1/` or `src/mc_server/tier2/` must be declared by the full contract. Calls with a literal status but a
    non-literal kind are checked against the union of every status the contract declares
    anywhere.
    """
    pairs: list[tuple[str, int]] = []
    status_only: list[int] = []
    fully_skipped = 0
    for path in _package_source_files():
        file_pairs, file_status_only, file_fully_skipped = _protocol_error_calls(path.read_text(encoding="utf-8"))
        pairs.extend(file_pairs)
        status_only.extend(file_status_only)
        fully_skipped += file_fully_skipped

    assert pairs, "expected to find at least one literal (kind, status) DspProtocolError construction"

    contract = mcdsp_contract()
    declared: set[tuple[str, int]] = set()
    for operation in contract.operations:
        for status, contracts in operation.responses.items():
            if status < 400:
                continue
            for _media_type, schema_id in contracts:
                if schema_id is None:
                    continue
                declared.add((_schema_kind(schema_id), status))
    declared_statuses = {status for _kind, status in declared}

    assert status_only, (
        "expected at least one DspProtocolError(...) call with a literal status but a "
        "non-literal kind, confirming the status-only branch is exercised"
    )
    for status in status_only:
        assert status in declared_statuses, (
            f"DspProtocolError(..., {status}, ...) with a non-literal kind is not among "
            f"the contract's declared error statuses {sorted(declared_statuses)}"
        )

    undeclared = {pair for pair in pairs if pair not in declared}
    # Every statically-literal DspProtocolError(kind, status, ...) construction under
    # src/mc_server/tier1/ or src/mc_server/tier2/ names a (kind, status) pair the contract declares as an error
    # response. There is no gap: the former "callback transition was superseded" race on
    # the automatic-callback delivery paths no longer raises a DspProtocolError at all --
    # it raises DspTransitionSuperseded, which carries no wire status precisely because,
    # by the time it fires, the peer callback has already been delivered and only the
    # local commit lost a race. This set-equality assertion is what keeps it that way: if
    # any call site ever introduces a (kind, status) pair the contract does not declare,
    # undeclared grows non-empty and this test fails, forcing a decision (declare the
    # status in the contract, or stop modelling it as a protocol error), rather than
    # letting an undeclared status slip toward an OpenAPIContractError at runtime.
    assert undeclared == set()
    # Pins the exact count of calls the scan could not check at all (neither part of
    # the pair was literal), mirroring the `assertions == 29` discipline above: if a
    # new fully-unchecked call site appears, this test forces a decision rather than
    # silently letting coverage shrink.
    assert fully_skipped == _EXPECTED_FULLY_SKIPPED
