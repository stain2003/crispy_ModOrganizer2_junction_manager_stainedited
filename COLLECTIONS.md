# Collection management (custom branch)

Add folder or drag and drop a local directory. A directory containing a regular
meta.ini file is a single Mod; otherwise its descendants are scanned recursively.
Scanning stops at each Mod boundary and skips nested reparse points. An empty
initial import is rejected. The import preview offers enabled or register-only.

Collections are logical groups. MO2 receives flat, same-name directory junctions,
not nested Collection directories. Each instance (identified by its mods path)
has its own desired selections. The tree checkbox controls link presence, not
MO2 profile enablement. A parent checkbox is a batch operation on current members.
Newly discovered members are always enabled by default.

Refresh scans registered Collections, preserves existing choices, removes owned
links for deleted members, and creates missing desired links. Deleted records are
discarded after cleanup; a later reappearance is a new enabled Mod. Empty
registered Collections remain registered. An inaccessible or incompletely read
Collection is not treated as deleted. Startup and language changes read only.

Same-name destinations are never automatically renamed or overwritten. Existing
correct owned links win over new claimants; two new enabled claimants remain
unlinked until resolved. Use the context menu to choose a source or disable
claimants. Ordinary directories and changed links are protected. Existing
unmanaged links appear under Non-Collection; explicitly importing their exact
source adopts them. Auto Link retains the upstream duplicate verification
behavior; converted links remain unmanaged unless explicitly imported.

Configuration is saved per mods path under
%LOCALAPPDATA%/JunctionManager/collections/ as versioned JSON, with a previous
backup and process-level lock. Corruption blocks writes; inspect the backup
manually before restoring. Do not edit configuration while MO2 is running.

Removing a Collection unregisters it and removes its owned links only. Removing
a member disables it. Removing a standalone unregisters it. Relinking a
Collection replaces its root and preserves choices for matching relative paths;
a partial failure can be repaired with Refresh after resolving the error.

Close games and tools before changing links. Source contents are shared, not
copied. This version does not edit modlist.txt, profiles or priority. MO2 may
change profile visibility/order after links disappear and reappear; test with a
disposable instance first.

Core tests: python -m unittest discover -s tests -v
The tests simulate links on Linux; Windows junctions and real MO2 UI still
require integration testing.
