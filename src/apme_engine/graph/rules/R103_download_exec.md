---
rule_id: R103
validator: native
description: Task executes content downloaded by a preceding task.
scope: task
ai_prompt: |
  This rule flags download-then-execute patterns — a supply chain risk.
  Check whether the download URL uses HTTPS from a trusted, pinned source
  and whether the downloaded artifact is verified (checksum, GPG). If the
  pattern is justified and verified, add "# noqa: R103" — but DO NOT
  modify the task itself. Your explanation MUST justify why the pattern is
  safe, e.g. "downloads from vendor HTTPS endpoint with checksum
  verification." If verification is missing, suggest adding checksum
  validation or using a package manager instead.
---

## Download exec (R103)

Checks APME's inbound and command module profiles. It searches preceding tasks in the same play for a download, then checks whether the downloaded destination is the artifact executed by a later command. The source URL may be literal or templated; the destination must name the same path (executing `/tmp/script.sh.bak` is not attributed to a download of `/tmp/script.sh`), and the path must be in an execution position (an operand of a read-only command such as `cat` does not count). Directory destinations match a file inside them, never the directory itself. Command execution is approximated locally: content run by an interpreter (shell/PowerShell command strings such as `bash -c`, Python/Perl launch calls and Perl/Ruby/PHP backtick commands, command substitutions, here-document bodies fed to a shell, piped content that a shell reads as commands, `find -exec` commands and launchers such as `java -jar`, `su -c` or `setsid`) is followed, while read-only operands (for example `cat`, `open(...).read()`, or a path printed after another word in a pipeline producer), comments, literal non-shell command strings and here-document bodies read as data are not. For `unarchive`, the destination only counts as downloaded content when `remote_src` is set. This is a local string-based analysis, not ARI annotation or path containment analysis.

### Example: violation

```yaml
- name: Test play
  hosts: localhost
  tasks:
    - name: Download script
      ansible.builtin.get_url:
        url: "{{ download_url }}"
        dest: /tmp/script.sh
    - name: Execute downloaded script
      ansible.builtin.command:
        cmd: /tmp/script.sh
```

### Example: pass

```yaml
- name: Simple command
  ansible.builtin.command:
    cmd: whoami
```
