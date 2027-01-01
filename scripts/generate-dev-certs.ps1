# Certificates for HTTPS on this computer. The work is in generate-dev-certs.sh, the same as on Linux
Set-Location "$PSScriptRoot/.."
New-Item -ItemType Directory -Force ./infra/nginx/certs | Out-Null
docker run --rm -v "${PWD}/infra/nginx/certs:/certs" -v "${PWD}/scripts/generate-dev-certs.sh:/make.sh:ro" alpine:3.22 sh /make.sh inside
