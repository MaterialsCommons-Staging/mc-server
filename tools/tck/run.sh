#!/usr/bin/env bash
# Linux runner: the validator shares loopback with its TLS-enabled test server.
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHON=${PYTHON:-python3}
TCK_IMAGE=${TCK_IMAGE:-eclipsedataspacetck/dsp-tck-runtime@sha256:02fc9fe4f5e7519284e235ac58ccda3a0fed85530c5e53d87bdb0893d5644bab}
TCK_LOG_DIR=${TCK_LOG_DIR:-$PWD/build/tck}
TCK_TIMEOUT=${TCK_TIMEOUT:-15m}
mkdir -p "$TCK_LOG_DIR"
TCK_LOG_DIR=$(cd "$TCK_LOG_DIR" && pwd)
export TCK_LOG_DIR SSL_CERT_FILE="$TCK_LOG_DIR/tls.crt"
container_name=mc-dsp-tck-$$
server_pid=
cleanup() {
    docker rm -f "$container_name" >/dev/null 2>&1 || true
    if [[ -n "$server_pid" ]]; then
        kill "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Refuse stale listeners rather than accidentally validating a different server.
"$PYTHON" -c 'import socket
for port in (8000, 8083, 8443):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))'
docker pull "$TCK_IMAGE"
docker image inspect --format '{{json .RepoDigests}}' "$TCK_IMAGE" >"$TCK_LOG_DIR/image.log"
# Compile only our selector; the Eclipse tests and assertions remain unchanged.
docker create --name "$container_name" "$TCK_IMAGE" >/dev/null
docker cp "$container_name:/app/tck-runtime.jar" "$TCK_LOG_DIR/tck-runtime.jar"
docker rm "$container_name" >/dev/null
javac --release 17 -cp "$TCK_LOG_DIR/tck-runtime.jar" -d "$TCK_LOG_DIR" tools/tck/Tier2Tck.java
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=localhost \
    -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
    -keyout "$TCK_LOG_DIR/tls.key" -out "$TCK_LOG_DIR/tls.crt" >"$TCK_LOG_DIR/tls.log" 2>&1
openssl pkcs12 -export -in "$TCK_LOG_DIR/tls.crt" -inkey "$TCK_LOG_DIR/tls.key" \
    -out "$TCK_LOG_DIR/tls.p12" -passout pass:changeit
# The image runs as UID 10100; these short-lived CI credentials are not secrets.
chmod 644 "$TCK_LOG_DIR/tls.p12"
keytool -importcert -noprompt -alias tck -file "$TCK_LOG_DIR/tls.crt" \
    -keystore "$TCK_LOG_DIR/trust-$$.p12" -storetype PKCS12 -storepass changeit
PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON" tools/tck/server.py >"$TCK_LOG_DIR/server.log" 2>&1 &
server_pid=$!
ready=0
for _ in $(seq 1 60); do
    kill -0 "$server_pid" 2>/dev/null || { cat "$TCK_LOG_DIR/server.log"; exit 1; }
    if curl --cacert "$TCK_LOG_DIR/tls.crt" --max-time 2 -fsS -o /dev/null \
        https://localhost:8000/dsp/.well-known/dspace-version; then ready=1; break; fi
    sleep 1
done
[[ "$ready" == 1 ]] || { echo 'Server did not become ready' >&2; exit 1; }
status=0
timeout --kill-after=10s "$TCK_TIMEOUT" docker run --rm --name "$container_name" --network host \
    --mount "type=bind,source=$TCK_LOG_DIR,target=/tck,readonly" \
    --mount "type=bind,source=$PWD/tools/tck/scenarios.txt,target=/tck-scenarios.txt,readonly" \
    --entrypoint java "$TCK_IMAGE" \
    -Djavax.net.ssl.trustStore="/tck/trust-$$.p12" -Djavax.net.ssl.trustStorePassword=changeit \
    -cp /app/tck-runtime.jar:/tck Tier2Tck /tck /tck-scenarios.txt \
    >"$TCK_LOG_DIR/validator.log" 2>&1 || status=$?
cat "$TCK_LOG_DIR/validator.log"
[[ "$status" == 0 ]] || exit "$status"
"$PYTHON" tools/check_tck_report.py "$TCK_LOG_DIR/validator.log"
