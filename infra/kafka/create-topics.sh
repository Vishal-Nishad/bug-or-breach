#!/bin/bash
# Creates the topics that are missing, and changes nothing about the others. Compose runs it at every start.
# Kafka creates no topic by itself here, so a wrong name in the code is an error and not a new topic.
set -e

create() { # topic, partitions, other settings. 30 days: the history can be read again
  /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --create --if-not-exists --topic "$1" \
    --partitions "$2" --replication-factor 1 --config retention.ms=2592000000 "${@:3}"
}
for topic in bookings.events releases.events agent.actions security.logins; do
  create "$topic" 3  # events with the same key stay in order
  # What the event service could not save. These messages also have the reason, so they may be a little larger
  create "$topic.failed" 1 --config max.message.bytes=2097152
done
