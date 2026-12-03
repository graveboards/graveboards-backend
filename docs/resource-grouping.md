# Resource grouping

Collection endpoints accept optional grouping parameters. Existing calls still return their ordinary resource arrays. Grouping uses the same authorization, visibility, search and filters as the collection endpoint.

## Query contract

- `group_by`: one of the endpoint's grouping IDs below.
- `group_key`: a JSON-encoded string, or JSON `null` for missing metadata. Omit this parameter to request group headings.
- `group_timezone`: an IANA timezone; defaults to UTC.
- `group_reference`: an ISO timestamp with a timezone. Date buckets use this anchor; keep it unchanged while paging. If omitted, the server uses the current time and returns the anchor.
- `limit` and `offset`: paginate headings when `group_key` is omitted, or items within the selected group when provided. Counts always cover all filtered matches.

Metadata responses contain `groups: [{key, label, rank, count}]`, `total_groups`, `total_items`, `reference` and `time_zone`. Group members return the usual resource array and `X-Total-Count`. Requested sorting applies within each group; explicit sorting gets an ID tie-breaker. Group queries are private and not HTTP-cached.

Unknown values have a null key and sort last, separately from any actual value whose name equals the fallback label. Named groups sort by case-insensitive label and key. Ordered categories and ranges use explicit ranks. Only nonempty groups are returned.

## Available groupings

| Endpoint | IDs |
| --- | --- |
| Requests | `status`, `age`, `requester`, `queue`, `mapper`, `artist`, `beatmapset_status` |
| Beatmapsets and beatmapset listings | `status`, `mapper`, `artist`, `updated`, `modes`, `source`, `genre`, `language` |
| Beatmaps and beatmap listings | `mode`, `stars`, `beatmapset`, `status`, `length`, `artist`, `keys` |
| Queues | `open`, `owner`, `visibility` |
| Users | `country`, `mode` |

`mapper` means the beatmapset host. User identity, rather than username, determines membership. Requests use their submitted snapshot; base beatmaps and beatmapsets use the highest snapshot number. Listing endpoints retain their existing current-listing joins.

Age buckets are calendar days in the requested timezone: future, today, yesterday, 2–6, 7–29 and 30+ days. Star bands are `[N, N+1)`. Length bands are `[0,120)`, `[120,240)`, `[240,360)` and 360+ seconds. Beatmapsets supporting more than one mode enter a single Multiple modes group. Key count groups apply to mania; other game modes remain together.
