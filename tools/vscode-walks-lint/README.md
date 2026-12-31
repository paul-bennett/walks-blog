# Walks Blog Lint Quick Fixes

This VS Code extension adds code actions to diagnostics produced by the
`lint walks-blog site` task. The task's problem matcher supplies each rule ID as
the diagnostic code.

## Run from source without installing Node.js

You can run this extension directly from its source using VS Code's
Extension Development Host. This does not require installing Node.js/npm or
packaging a VSIX; VS Code supplies the extension runtime.

1. Copy `examples/launch.json` to the site's `.vscode/launch.json`.
2. Adjust `--extensionDevelopmentPath` if the theme is not at
   `themes/walks-blog`.
3. Press F5 and choose **Run Walks Blog Lint Quick Fixes** if prompted. VS Code
   opens a separate Extension Development Host window.
4. In that window, run the site's lint task and use **Cmd+.** (or **Ctrl+.**)
   on a lint finding.

This runs the extension from the checkout; it is not installed into your
regular VS Code window. Start the Extension Development Host again with F5
when you want to use it.

The extension still needs a site lint task whose problem matcher sets the
diagnostic `code` to the rule ID. Merge `examples/tasks.json` into the site's
`.vscode/tasks.json` if you do not already have a suitable task. Adjust the
Python executable and `prebuild.py` path to match the site layout.

## Package a VSIX for distribution without Node.js

The source checkout does not include a prebuilt VSIX. A maintainer can create
one using the system `zip` utility; users can install it through
**Extensions: Install from VSIX...**. No Node.js, npm, or third-party
packaging tools are needed:

1. From this directory, run:
   ```sh
   ./package-vsix.sh
   ```
2. Share the generated `walks-blog-lint-0.1.0.vsix`. To choose another output
   path, pass it as the first argument.

The script packages only the extension manifest, implementation, and README.
Keep its version, publisher, and extension ID in sync with `package.json` when
changing the extension metadata.

For `near-misses`, the provider offers fixes to:

- add the hill ID to `hills` or `hills_ignored`; or
- add `near-misses` to `maintenance_ignore`.

For every lint diagnostic with a rule ID, it also offers to add that rule to
`maintenance_ignore`. These fixes append to existing flow lists or simple
multi-line block lists, including indentless YAML sequences. For
`location-warning`, it additionally offers to set
`strip_location: true`. `distance-discrepancy` can update the existing
`distance_mi`/`distance_km` values to the track distance, `ascent-discrepancy`
can set an existing top-level `ascent_m` to the track ascent in metres, and an
`invalid-frontmatter-type` list-field diagnostic can convert its scalar to a
YAML block list. `duration-discrepancy` can set an existing duration field to
the track value; `implausible-walk-stats` offers a swap only when the reported
problem is that moving time exceeds elapsed time; and `duplicate-tags` removes
duplicates from simple flow or block YAML lists. These fixes are limited to
simple frontmatter forms and otherwise offer no edit. Fixes that need editorial
judgment or information the diagnostic does not contain (for example, choosing
a category or writing image alt text) are intentionally left for the author
rather than guessed.
