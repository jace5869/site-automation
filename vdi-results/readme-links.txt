T-1129y: README.md links to docs/*.md#anchor (tag v1.146.1)
Result: NONE broken. All 19 such links resolve: the file exists and a heading makes that anchor.
Anchor rule applied: heading text lower-cased, backticks dropped, every character that is not a-z 0-9 space _ -
removed, spaces -> hyphens. An id="..."/name="..." in the file was accepted as a fallback (none was needed).

The 19 links checked (README.md line | target):
  60 | docs/RUNBOOKS.md#fapolicyd-playbooksfapolicydyml
  74 | docs/STIG_DRIFT.md#windows-servers
  75 | docs/STIG_DRIFT.md#the-stig-recheck
  76 | docs/STIG_DRIFT.md#updating-stig-manager-with-an-approval
  90 | docs/TRUST_STORES.md#windows
  91 | docs/WINDOWS.md#local-group-members
  92 | docs/WINDOWS.md#schedule-a-restart
  93 | docs/WINDOWS.md#schedule-a-restart
  98 | docs/VMWARE.md#request-a-certificate-now
  99 | docs/VMWARE.md#installing-the-issued-certificates-of-vcenter-and-the-esxi-hosts-with-an-approval
  101 | docs/CERT_INSTALL.md#keeping-the-ca-bundle-current
  118 | docs/SERVICENOW_SETUP.md#mid-servers
  118 | docs/SERVICENOW_SETUP.md#self-hosted-instance
  131 | docs/ACTIVE_DIRECTORY.md#account-lockout
  158 | docs/NETAPP.md#expand-a-volume
  180 | docs/EXECUTION_ENVIRONMENT.md#step-3-use-it
  181 | docs/SITE_PORTAL.md#setting-it-up-in-aap
  183 | docs/WEB_REPORTS.md#the-copy-job-report-templates-in-any-execution-environment
  213 | docs/VARIABLES_REFERENCE.md#aap_health
Note on the oddest one, README.md:60 -> docs/RUNBOOKS.md#fapolicyd-playbooksfapolicydyml: it resolves because the
heading "fapolicyd (`playbooks/fapolicyd.yml`)" normalises to exactly that - the slash and the dot are removed
rather than turned into hyphens. It looks wrong but is right.
Scope: only links of the form [text](docs/<file>.md#<anchor>) as the task states. README links with no anchor,
links to non-docs paths, and bare #anchor links were not checked here (the no-anchor case is T-1129j, which found
none broken).
