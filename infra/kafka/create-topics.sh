#!/bin/bash
# Creates the topics that are missing, and changes nothing about the others. Compose runs it at every start.
# Kafka creates no topic by itself here, so a wrong name in the code is an error and not a new topic.
set -e

for topic in bookings.events releases.events; do
  # 3 partitions: events with the same key stay in order. 30 days: the history can be read again
  /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --create --if-not-exists --topic "$topic" \
    --partitions 3 --replication-factor 1 --config retention.ms=2592000000
done
