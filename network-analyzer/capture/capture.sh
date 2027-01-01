#!/bin/sh
# Gives the packets of one container to the network analyzer. It shares the network of that container, and may only listen.
#
# The packets go into a pipe and never to the disk. If nobody reads the pipe, tcpdump waits and forgets packets, and the
# container that it watches notices nothing.
#
#   SERVICE  the name of the container that it watches
#   PEERS    the services that this one should talk to. The analyzer needs their addresses to know the names
#   FILTER   which packets
set -e
pipe=/packets/$SERVICE.pcap
names=/packets/$SERVICE.names
[ -p "$pipe" ] || { rm -f "$pipe"; mkfifo -m 644 "$pipe"; }

write_names() {
  ip -4 -o addr | awk -v me="$SERVICE" '$2 != "lo" { sub("/.*", "", $4); print $4, me }'
  for peer in $PEERS; do getent hosts "$peer" | awk -v name="$peer" '{ print $1, name }'; done
}
(
  while :; do
    write_names > "$names.new"
    # Docker replaced the container that we watch. Its old network is empty for ever, and "no packets" would look like peace.
    # So stop: then the analyzer knows that nobody captures. Compose starts us again together with the new container
    grep -q " $SERVICE$" "$names.new" || { echo "$SERVICE has no network any more" >&2; kill -TERM 1; exit; }
    mv "$names.new" "$names"
    sleep 5
  done
) &

# 4096 bytes are enough for the greeting of a TLS connection
exec tcpdump -i any -n -U -s 4096 -B 4096 -w "$pipe" "ip and tcp and not net 127.0.0.0/8 and ($FILTER)"
