#!/bin/sh
# Runs in the network of one container, and makes the way to it bad.
#
#   way.sh lose 0.05          loses 5% of its packets, in both directions. The rules stay when this program ends
#   way.sh late 5432 300      what the two versions ask on this port arrives 300 ms later, until this program ends
#   way.sh break 5432         some of their connections to this port break off every few seconds, until this program ends
#   way.sh good               takes all rules away
#
# What a container says to itself (lo) stays good. So its health check and Docker's DNS do not notice it.
set -e

good() {
  iptables -F INPUT
  iptables -F OUTPUT
  iptables -t nat -F PREROUTING  # never the whole table: Docker's own DNS has rules in it
}

# The new connections of the two versions go through Toxiproxy. Monitoring and the other services still have the direct way
through_toxiproxy() {
  trap 'good; exit 0' TERM INT
  LOG_LEVEL=error toxiproxy -host 127.0.0.1 &
  sleep 1
  toxiproxy-cli create -l "0.0.0.0:1$1" -u "127.0.0.1:$1" way
  for version in app app-v2; do
    address=$(getent hosts "$version" | awk '{ print $1 }')
    iptables -t nat -A PREROUTING -s "$address" -p tcp --dport "$1" -j REDIRECT --to-ports "1$1"
    # A connection from before must not keep the good way. Its next packet closes it
    iptables -A INPUT -s "$address" -p tcp --dport "$1" -j REJECT --reject-with tcp-reset
  done
}

good
case "$1" in
  good) ;;
  lose)
    iptables -A INPUT ! -i lo -m statistic --mode random --probability "$2" -j DROP
    iptables -A OUTPUT ! -o lo -m statistic --mode random --probability "$2" -j DROP
    ;;
  late)
    through_toxiproxy "$2"
    toxiproxy-cli toxic add -t latency -a "latency=$3" -a "jitter=$(($3 / 10))" way
    while :; do sleep 1; done
    ;;
  break)
    through_toxiproxy "$2"
    while :; do
      sleep 3
      toxiproxy-cli toxic add -t reset_peer -n now --toxicity 0.5 way >/dev/null
      sleep 1
      toxiproxy-cli toxic remove -n now way >/dev/null
    done
    ;;
  *) echo "unknown: $1" >&2; exit 1 ;;
esac
