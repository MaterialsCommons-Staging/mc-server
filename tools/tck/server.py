"""CI-only fixtures and timing controls around the real Tier-1 application."""

import asyncio
import os
from dataclasses import replace
from pathlib import Path

import uvicorn
from httk.serve.http.webhook import PinnedHttpsJsonPoster
from starlette.responses import Response
from starlette.types import ASGIApp

from mc_server.dsp_tier1 import DSP_CONTEXT
from mc_server.server import create_app

BASE = "https://localhost:8000"
CALLBACK = "https://localhost:8443"
SCENARIOS = tuple(
    line
    for line in Path(__file__).with_name("scenarios.txt").read_text().splitlines()
    if line and not line.startswith("#")
)
HELD_REQUESTS = {"CN:02-02", "TP:02-05", "TP:03-01", "TP:03-02"}


async def prepare_app(directory: Path) -> ASGIApp:
    """Seed a finalized transfer fixture, then enable real TLS callback delivery.

    :param directory: Directory receiving the generated TCK configuration.
    :return: The real application wrapped in CI-only timing controls.
    """
    callbacks = []
    seeding = True
    transport = PinnedHttpsJsonPoster(allow_private_addresses=True)

    async def sender(url, document):
        if seeding:
            callbacks.append(document)
            return 204
        if not url.startswith(CALLBACK + "/"):
            raise ValueError("TCK callbacks must use the fixed local TLS listener")
        return await transport(url, document)

    app = create_app(BASE, callback_sender=sender)
    connector = app.state.prototype_provider.connector
    dataset = BASE + "/datasets/dataset1"
    request = {
        "@context": [DSP_CONTEXT],
        "@type": "ContractRequestMessage",
        "consumerPid": "tck-fixture",
        "callbackAddress": CALLBACK,
        "offer": {"@id": dataset + "#offer", "@type": "Offer", "target": dataset, "permission": [{"action": "use"}]},
    }
    negotiation = await connector.request_negotiation(request)
    await connector.drain_automatic()
    agreement = callbacks[0]["agreement"]["@id"]
    await connector.verify_agreement(
        negotiation["providerPid"],
        {
            "@context": [DSP_CONTEXT],
            "@type": "ContractAgreementVerificationMessage",
            "providerPid": negotiation["providerPid"],
            "consumerPid": "tck-fixture",
        },
    )
    await connector.drain_automatic()
    assert (await connector.get_negotiation(negotiation["providerPid"]))["state"] == "FINALIZED"
    seeding = False
    config = Path("tck.properties").read_text()
    for scenario in SCENARIOS:
        key = scenario.replace(":", "_").replace("-", "_")
        if scenario.startswith("CN:"):
            config += f"\n{key}_DATASETID={dataset}\n{key}_OFFERID={dataset}#offer\n"
        elif scenario.startswith("TP:"):
            config += f"\n{key}_AGREEMENTID={agreement}\n{key}_FORMAT=http://publications.europa.eu/resource/authority/file-type/CSV\n"
    (directory / "tck.properties").write_text(config)

    async def controlled_app(scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/_tck/scenario/"):
            scenario = scope["path"].removeprefix("/_tck/scenario/")
            if scope["method"] != "POST" or scenario not in SCENARIOS:
                await Response(status_code=404)(scope, receive, send)
                return
            await connector.drain_automatic()
            connector.config = replace(connector.config, automatic_progression=scenario not in HELD_REQUESTS)
            await Response(status_code=204)(scope, receive, send)
            return
        await app(scope, receive, send)

    return controlled_app


async def main() -> None:
    """Serve CI fixtures over verified TLS, bound to loopback only."""
    directory = Path(os.environ["TCK_LOG_DIR"])
    app = await prepare_app(directory)
    await uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=8000,
            ssl_certfile=str(directory / "tls.crt"),
            ssl_keyfile=str(directory / "tls.key"),
        )
    ).serve()


if __name__ == "__main__":
    asyncio.run(main())
