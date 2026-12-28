# Mapping and operating assumptions

These decisions cover fields and delivery behavior that the three supplied contracts leave open.
Mapping version 3 adds temperature and movement diagnostics. Existing outputs retain their stored version.

## Identity and access

### A-01 Account boundary
**Decision:** Resolve the API key first. Inherit a missing AccountId and reject an explicit mismatch before deduplication.\
**Reason:** The authenticated account owns both readings.\
**Tradeoff:** A snapshot without AccountId can be accepted independently by multiple accounts.\
**Revisit when:** The provider adds signed tenant claims.

### A-02 Device identity
**Decision:** Use the top-level 15-digit DeviceId as IMEI and DeviceName as device_id. Warn on a shipment mismatch.\
**Reason:** One shipment can involve multiple devices. EntityName is configurable.\
**Tradeoff:** A missing identifier cannot be recovered from a friendly name.\
**Revisit when:** A trusted registry provides unambiguous device aliases.

## Time

### A-03 Epoch units and clock skew
**Decision:** Accept milliseconds within MIN_EVENT_TIMESTAMP_MS inclusive and MAX_EVENT_TIMESTAMP_MS exclusive. Convert seconds only when offset-aware UTC agrees. Warn on disagreement or timestamps over 24 hours beyond receipt.\
**Reason:** Device clocks drift and delivery can be delayed.\
**Tradeoff:** Plausible milliseconds win over conflicting text. Late snapshots remain usable.\
**Revisit when:** Device-specific clock drift or finer time precision becomes available.

## Measurements

### A-04 Primary temperature
**Decision:** Map Temperature.Celsius alone. The sentinels 327.67 and −32768 produce null and SUSPICIOUS_TEMPERATURE. The same probe values only warn. Preserve other values outside the configured bounds with IMPLAUSIBLE_TEMPERATURE.\
**Reason:** Probe placement and the product temperature relationship are unknown.\
**Tradeoff:** A true extreme can resemble a sentinel. Raw input remains available.\
**Revisit when:** Hardware documentation defines fault codes or identifies the product sensor.

### A-05 Types and rounding
**Decision:** Coerce bounded numeric measurement strings with COERCED_STRING. Null invalid optional fields with a field warning. Preserve zero, primary null and all raw values. Use decimal ties away from zero, with 2 places for Celsius and dBm, 1 for humidity and lux, and 3 for acceleration.\
**Reason:** One malformed peripheral value should not discard usable measurements.\
**Tradeoff:** Sample 8 deliberately relaxes strict input typing. Identity and epoch fields remain strict.\
**Revisit when:** The provider guarantees strict numeric delivery.

## Location

### A-06 Coordinates and accuracy
**Decision:** Preserve coordinates. Classify unrounded meters at 50 and 200, then round to a whole meter. Negative accuracy becomes null with a warning. Map gps, wifi and cell to GPS, WiFi and Cellular.\
**Reason:** Classification should survive display rounding.\
**Tradeoff:** A displayed 50 m can still be Medium.\
**Revisit when:** A calibrated provider accuracy scale becomes available.

### A-07 Address components
**Decision:** Keep the full string and extract recognizable US and UK components. Leave street and unknown components null.\
**Reason:** This matches the supplied example without external requests.\
**Tradeoff:** Unrecognized formats yield fewer structured values.\
**Revisit when:** An approved address parser can be used.

## Data quality

### A-08 Movement, conflicts and late arrivals
**Decision:** Compare the latest earlier committed device point within the account. Subtract both nonnegative accuracy radii from spherical distance, floor at zero and compare to elapsed time times MAX_PLAUSIBLE_SPEED_KMH. Missing accuracy contributes zero. Preserve conflicts at identical normalized times and warn on the later commit.\
**Reason:** Account/device serialization prevents two concurrent corrections from both missing a conflict.\
**Tradeoff:** Processing order affects warnings. Late data never rewrites earlier committed results. A speed warning describes possible movement, not a verified physical incident.\
**Revisit when:** A sequence number or a separate reconciliation job permits ordering historical data.

## Storage and retention

### A-09 Identity and evidence
**Decision:** Hash compact, sorted UTF-8 JSON within account and provider. Keep raw_events indefinitely. Expire authenticated rejected byte bodies after the configured retention period in bounded worker passes.\
**Reason:** Snapshots have no immutable upstream ID. The accepted fingerprint is the duplicate check.\
**Tradeoff:** Identical independent payloads collapse. Optional metadata edits, omitted versus explicit account and decimal spelling can create distinct events. Historical rows consume space.\
**Revisit when:** A source ID or an agreed retention and archival policy exists.

## Hosting

### A-10 Processing availability
**Decision:** Use Vercel Hobby and Neon Free for synthetic traffic. Run one independent daemon during active service windows.\
**Reason:** Intake and processing share durable state while using separate compute.\
**Tradeoff:** Polling consumes database compute while idle. Stopping the daemon delays all new results and retention.\
**Revisit when:** An always-available service commitment or sustained backlog requires new capacity.
