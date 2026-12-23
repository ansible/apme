---
rule_id: L055
validator: native
description: Role meta video_links should be valid URLs.
scope: role
---

## Meta video links (L055)

Role meta `video_links` entries must be valid HTTP(S) URLs. Entries may be a
URL string or a mapping with a `url` key, which is the form Galaxy role
metadata uses (an optional `title` is ignored by this rule).

Requires ROLE node context; cannot be tested in the playbook-only harness.

### Example: violation

```yaml
galaxy_info:
  role_name: my_role
  video_links:
    - not-a-valid-url
    - url: ftp://invalid-scheme.example.com/video
      title: Bad scheme
```

### Example: pass

```yaml
galaxy_info:
  role_name: my_role
  video_links:
    - https://www.youtube.com/watch?v=example
    - url: https://www.youtube.com/watch?v=example
      title: Example video
```
