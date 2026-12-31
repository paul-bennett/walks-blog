const vscode = require("vscode");

// function diagnosticCode(diagnostic) {
//     const code = diagnostic.code;
//     if (typeof code === "string" || typeof code === "number") {
//         return String(code);
//     }
//     return code && code.value !== undefined ? String(code.value) : "";
// }

function diagnosticCode(diagnostic) {
    const code = diagnostic.code;
    const value = typeof code === "string" || typeof code === "number"
        ? String(code)
        : code && code.value !== undefined ? String(code.value) : "";

    return value.startsWith("near-misses--") ? "near-misses" : value;
}

function frontMatterEnd(document) {
    if (document.lineCount < 3 || document.lineAt(0).text.trim() !== "---") {
        return -1;
    }

    for (let line = 1; line < document.lineCount; line += 1) {
        if (/^(---|\.\.\.)\s*$/.test(document.lineAt(line).text)) {
            return line;
        }
    }
    return -1;
}

function blockListEntries(document, endLine, line, keyIndent) {
    const entries = [];
    let listIndent;
    let lastEntryLine = -1;

    for (let nextLine = line + 1; nextLine < endLine; nextLine += 1) {
        const nextText = document.lineAt(nextLine).text;
        if (!nextText.trim() || /^\s*#/.test(nextText)) {
            continue;
        }

        const item = nextText.match(/^(\s*)-\s*(.*?)(?:\s+#.*)?$/);
        if (item && item[1].length >= keyIndent) {
            if (listIndent !== undefined && item[1].length !== listIndent) {
                return undefined;
            }
            listIndent = item[1].length;
            entries.push(item[2].trim().replace(/^["']|["']$/g, ""));
            lastEntryLine = nextLine;
            continue;
        }

        if (nextText.match(/^\s*/)[0].length <= keyIndent) {
            break;
        }
        return undefined;
    }

    return { entries, listIndent, lastEntryLine };
}

function addBracketedListEntry(document, endLine, fieldName, entry) {
    const escapedFieldName = fieldName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const fieldPrefix = new RegExp(`^(\\s*(?:${escapedFieldName}|["']${escapedFieldName}["'])\\s*:\\s*)`);
    const bracketValue = /^\[([^\]]*)\](\s*(?:#.*)?)$/;
    const scalarValue = /^([^#\r\n]*?)(\s*(?:#.*)?)$/;

    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        const prefix = text.match(fieldPrefix);
        if (!prefix) {
            continue;
        }

        const value = text.slice(prefix[1].length);
        const parsed = value.match(bracketValue);
        if (parsed) {
            const entries = parsed[1].split(",").map((item) => item.trim()).filter(Boolean);
            if (entries.includes(entry)) {
                return undefined;
            }

            const separator = entries.length ? ", " : "";
            const edit = new vscode.WorkspaceEdit();
            const insertionColumn = prefix[1].length + 1 + parsed[1].trimEnd().length;
            edit.insert(document.uri, new vscode.Position(line, insertionColumn), `${separator}${entry}`);
            return edit;
        }

        const scalar = value.match(scalarValue);
        if (!scalar) {
            return undefined;
        }
        const existing = scalar[1].trim();
        if (!existing) {
            const keyIndent = prefix[1].match(/^\s*/)[0].length;
            const blockList = blockListEntries(document, endLine, line, keyIndent);
            if (!blockList) {
                return undefined;
            }

            if (blockList.entries.length) {
                if (blockList.entries.includes(entry)) {
                    return undefined;
                }

                const eol = document.eol === vscode.EndOfLine.CRLF ? "\r\n" : "\n";
                const indentation = " ".repeat(blockList.listIndent);
                const edit = new vscode.WorkspaceEdit();
                edit.insert(
                    document.uri,
                    new vscode.Position(blockList.lastEntryLine + 1, 0),
                    `${indentation}- ${entry}${eol}`,
                );
                return edit;
            }

            const edit = new vscode.WorkspaceEdit();
            edit.replace(
                document.uri,
                new vscode.Range(line, prefix[1].length, line, prefix[1].length + scalar[1].length),
                `[${entry}]${scalar[2].startsWith("#") ? " " : ""}`,
            );
            return edit;
        }
        if (existing === entry) {
            return undefined;
        }

        const edit = new vscode.WorkspaceEdit();
        edit.replace(
            document.uri,
            new vscode.Range(line, prefix[1].length, line, prefix[1].length + scalar[1].length),
            `[${existing}, ${entry}]`,
        );
        return edit;
    }

    const eol = document.eol === vscode.EndOfLine.CRLF ? "\r\n" : "\n";
    const edit = new vscode.WorkspaceEdit();
    edit.insert(document.uri, new vscode.Position(endLine, 0), `${fieldName}: [${entry}]${eol}`);
    return edit;
}

function nearMissFix(document, diagnostic, fieldName = "hills") {
    const match = diagnostic.message.match(/DoBIH #(\d+)/);
    if (!match) {
        return undefined;
    }

    const hillId = match[1];
    const endLine = frontMatterEnd(document);
    if (endLine < 0) {
        return undefined;
    }
    return addBracketedListEntry(document, endLine, fieldName, hillId);
}

async function addHillListEntry(uri, fieldName, hillId) {
    const document = await vscode.workspace.openTextDocument(uri);
    const endLine = frontMatterEnd(document);
    if (endLine < 0) {
        await vscode.window.showErrorMessage("Could not add the hill because the document has no front matter.");
        return;
    }

    const edit = addBracketedListEntry(document, endLine, fieldName, hillId);
    if (!edit) {
        return;
    }

    if (!await vscode.workspace.applyEdit(edit)) {
        await vscode.window.showErrorMessage(`Could not add DoBIH hill ${hillId} to ${fieldName}.`);
    }
}

function maintenanceIgnoreFix(document, endLine, rule) {
    const bracketLine = /^(\s*maintenance_ignore:\s*)\[([^\]]*)\](\s*(?:#.*)?)$/;
    const scalarLine = /^(\s*maintenance_ignore:\s*)([^#\r\n]*?)(\s*(?:#.*)?)$/;
    const normalizedRule = rule.toLowerCase().replace(/_/g, "-");

    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        if (!/^\s*maintenance_ignore\s*:/.test(text)) {
            continue;
        }

        const parsed = text.match(bracketLine);
        if (parsed) {
            const entries = parsed[2].split(",").map((item) =>
                item.trim().replace(/^["']|["']$/g, "").toLowerCase().replace(/_/g, "-"),
            );
            if (entries.includes(normalizedRule) || entries.includes("all") || entries.includes("*") || entries.includes("true")) {
                return undefined;
            }

            const separator = parsed[2].trim() ? ", " : "";
            const edit = new vscode.WorkspaceEdit();
            const insertionColumn = parsed[1].length + parsed[2].trimEnd().length;
            edit.insert(document.uri, new vscode.Position(line, insertionColumn), `${separator}${normalizedRule}`);
            return edit;
        }

        const scalar = text.match(scalarLine);
        if (!scalar) {
            return undefined;
        }
        const existing = scalar[2].trim().replace(/^["']|["']$/g, "");
        const normalizedExisting = existing.toLowerCase().replace(/_/g, "-");
        if (!existing) {
            const keyIndent = scalar[1].match(/^\s*/)[0].length;
            const blockList = blockListEntries(document, endLine, line, keyIndent);
            if (!blockList) {
                return undefined;
            }
            const normalizedEntries = blockList.entries.map((item) =>
                item.toLowerCase().replace(/_/g, "-"),
            );
            if (normalizedEntries.includes(normalizedRule) ||
                normalizedEntries.includes("all") ||
                normalizedEntries.includes("*") ||
                normalizedEntries.includes("true")) {
                return undefined;
            }
            if (blockList.entries.length) {
                const eol = document.eol === vscode.EndOfLine.CRLF ? "\r\n" : "\n";
                const indentation = " ".repeat(blockList.listIndent);
                const edit = new vscode.WorkspaceEdit();
                edit.insert(
                    document.uri,
                    new vscode.Position(blockList.lastEntryLine + 1, 0),
                    `${indentation}- ${normalizedRule}${eol}`,
                );
                return edit;
            }
        }
        if ([normalizedRule, "all", "*", "true"].includes(normalizedExisting)) {
            return undefined;
        }

        const edit = new vscode.WorkspaceEdit();
        edit.replace(
            document.uri,
            new vscode.Range(line, scalar[1].length, line, scalar[1].length + scalar[2].length),
            existing ? `[${existing}, ${normalizedRule}]` : `[${normalizedRule}]`,
        );
        return edit;
    }

    const eol = document.eol === vscode.EndOfLine.CRLF ? "\r\n" : "\n";
    const edit = new vscode.WorkspaceEdit();
    edit.insert(document.uri, new vscode.Position(endLine, 0), `maintenance_ignore: [${normalizedRule}]${eol}`);
    return edit;
}

function stripLocationFix(document, endLine) {
    const keyLine = /^(\s*strip_location:\s*)([^#\r\n]*?)(\s*(?:#.*)?)$/;
    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        if (!/^\s*strip_location\s*:/.test(text)) {
            continue;
        }

        const parsed = text.match(keyLine);
        if (!parsed) {
            return undefined;
        }
        if (parsed[2].trim().toLowerCase() === "true") {
            return undefined;
        }

        const edit = new vscode.WorkspaceEdit();
        edit.replace(
            document.uri,
            new vscode.Range(line, parsed[1].length, line, parsed[1].length + parsed[2].length),
            "true",
        );
        return edit;
    }

    const eol = document.eol === vscode.EndOfLine.CRLF ? "\r\n" : "\n";
    const edit = new vscode.WorkspaceEdit();
    edit.insert(document.uri, new vscode.Position(endLine, 0), `strip_location: true${eol}`);
    return edit;
}

function listFieldFix(document, endLine, fieldName) {
    const keyLine = new RegExp(`^(\\s*${fieldName}:\\s*)([^#\\r\\n]*?)(\\s*(?:#.*)?)$`);
    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        if (!new RegExp(`^\\s*${fieldName}\\s*:`).test(text)) {
            continue;
        }

        const parsed = text.match(keyLine);
        const scalar = parsed && parsed[2].trim();
        if (!parsed || !scalar || scalar.startsWith("[") || scalar.startsWith("{")) {
            return undefined;
        }

        const indentation = parsed[1].match(/^\s*/)[0];
        const edit = new vscode.WorkspaceEdit();
        edit.replace(
            document.uri,
            new vscode.Range(line, parsed[1].length, line, parsed[1].length + parsed[2].length),
            `\n${indentation}  - ${scalar}`,
        );
        return edit;
    }
    return undefined;
}

function distanceFromTrackFix(document, endLine, diagnostic) {
    const match = diagnostic.message.match(/track ([\d.]+) mi/);
    if (!match) {
        return undefined;
    }
    const trackMiles = Number(match[1]);
    if (!Number.isFinite(trackMiles)) {
        return undefined;
    }

    const edits = new vscode.WorkspaceEdit();
    let updated = false;
    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        const field = text.match(/^(\s*)(distance_mi|distance_km)(\s*:\s*)([^#\r\n]*?)(\s*(?:#.*)?)$/);
        if (!field) {
            continue;
        }

        const value = field[2] === "distance_mi"
            ? trackMiles.toFixed(2)
            : (trackMiles * 1.609344).toFixed(2);
        const start = field[1].length + field[2].length + field[3].length;
        edits.replace(
            document.uri,
            new vscode.Range(line, start, line, start + field[4].length),
            value,
        );
        updated = true;
    }
    return updated ? edits : undefined;
}

function ascentFromTrackFix(document, endLine, diagnostic) {
    const match = diagnostic.message.match(/track `([\d]+) m`/);
    if (!match) {
        return undefined;
    }

    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        const field = text.match(/^(ascent_m\s*:\s*)([^#\r\n]*?)(\s*(?:#.*)?)$/);
        if (!field) {
            continue;
        }

        const edit = new vscode.WorkspaceEdit();
        edit.replace(
            document.uri,
            new vscode.Range(line, field[1].length, line, field[1].length + field[2].length),
            match[1],
        );
        return edit;
    }
    return undefined;
}

function durationFromTrackFix(document, endLine, diagnostic) {
    const match = diagnostic.message.match(
        /Front matter `(elapsed_duration|moving_duration|duration): [^`]*` vs track `([^`]+)`/,
    );
    if (!match) {
        return undefined;
    }

    const fieldName = match[1];
    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        const field = text.match(new RegExp(`^(${fieldName}:\\s*)([^#\\r\\n]*?)(\\s*(?:#.*)?)$`));
        if (!field || !field[2].trim() || /^[\[{]/.test(field[2].trim())) {
            continue;
        }

        const edit = new vscode.WorkspaceEdit();
        edit.replace(
            document.uri,
            new vscode.Range(line, field[1].length, line, field[1].length + field[2].length),
            JSON.stringify(match[2]),
        );
        return edit;
    }
    return undefined;
}

function swapDurationFieldsFix(document, endLine) {
    const fields = {};
    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        const field = text.match(/^(moving_duration|elapsed_duration):\s*([^#\r\n]*?)(\s*(?:#.*)?)$/);
        if (field && field[2].trim() && !/^[\[{]/.test(field[2].trim())) {
            fields[field[1]] = { line, value: field[2] };
        }
    }

    if (!fields.moving_duration || !fields.elapsed_duration) {
        return undefined;
    }

    const edit = new vscode.WorkspaceEdit();
    for (const [fieldName, replacement] of [
        ["moving_duration", fields.elapsed_duration.value],
        ["elapsed_duration", fields.moving_duration.value],
    ]) {
        const field = document.lineAt(fields[fieldName].line).text.match(
            new RegExp(`^(${fieldName}:\\s*)([^#\\r\\n]*?)(\\s*(?:#.*)?)$`),
        );
        if (!field) {
            return undefined;
        }
        edit.replace(
            document.uri,
            new vscode.Range(
                fields[fieldName].line,
                field[1].length,
                fields[fieldName].line,
                field[1].length + field[2].length,
            ),
            replacement,
        );
    }
    return edit;
}

function splitFlowList(contents) {
    const items = [];
    let start = 0;
    let quote = "";
    let escaped = false;
    for (let index = 0; index < contents.length; index += 1) {
        const char = contents[index];
        if (quote === '"') {
            if (escaped) {
                escaped = false;
            } else if (char === "\\") {
                escaped = true;
            } else if (char === '"') {
                quote = "";
            }
        } else if (quote === "'") {
            if (char === "'" && contents[index + 1] === "'") {
                index += 1;
            } else if (char === "'") {
                quote = "";
            }
        } else if ((char === '"' || char === "'") && !contents.slice(start, index).trim()) {
            quote = char;
        } else if (char === ",") {
            items.push(contents.slice(start, index));
            start = index + 1;
        }
    }
    if (quote) {
        return undefined;
    }
    items.push(contents.slice(start));
    return items;
}

function tagSlug(value) {
    let text = value.trim();
    if (text.startsWith('"') && text.endsWith('"')) {
        try {
            text = JSON.parse(text);
        } catch (_error) {
            return undefined;
        }
    } else if (text.startsWith("'") && text.endsWith("'")) {
        text = text.slice(1, -1).replace(/''/g, "'");
    }
    if (typeof text !== "string") {
        return undefined;
    }
    const normalized = text.normalize("NFKD").replace(/[^\x00-\x7F]/g, "")
        .toLowerCase().trim().replace(/['’]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    return normalized || "item";
}

function removeDuplicateTagsFix(document, endLine) {
    for (let line = 1; line < endLine; line += 1) {
        const text = document.lineAt(line).text;
        const flow = text.match(/^(\s*tags:\s*)\[([^\]]*)\](\s*(?:#.*)?)$/);
        if (flow) {
            const items = splitFlowList(flow[2]);
            if (!items) {
                return undefined;
            }
            const seen = new Set();
            const unique = [];
            let hasDuplicates = false;
            for (const item of items) {
                const slug = tagSlug(item);
                if (!slug) {
                    return undefined;
                }
                if (seen.has(slug)) {
                    hasDuplicates = true;
                } else {
                    seen.add(slug);
                    unique.push(item.trim());
                }
            }
            if (!hasDuplicates) {
                return undefined;
            }
            const edit = new vscode.WorkspaceEdit();
            edit.replace(
                document.uri,
                new vscode.Range(line, flow[1].length + 1, line, flow[1].length + 1 + flow[2].length),
                unique.join(", "),
            );
            return edit;
        }

        if (!/^\s*tags\s*:\s*(?:#.*)?$/.test(text)) {
            continue;
        }

        const seen = new Set();
        const duplicateLines = [];
        for (let itemLine = line + 1; itemLine < endLine; itemLine += 1) {
            const itemText = document.lineAt(itemLine).text;
            if (!itemText.trim() || /^\s*#/.test(itemText)) {
                continue;
            }
            if (!/^\s+/.test(itemText)) {
                break;
            }
            const item = itemText.match(/^(\s+-\s+)(.*?)(\s+#.*)?$/);
            if (!item || !item[2].trim()) {
                return undefined;
            }
            const slug = tagSlug(item[2]);
            if (!slug) {
                return undefined;
            }
            if (seen.has(slug)) {
                duplicateLines.push(itemLine);
            } else {
                seen.add(slug);
            }
        }
        if (!duplicateLines.length) {
            return undefined;
        }

        const edit = new vscode.WorkspaceEdit();
        for (const duplicateLine of duplicateLines) {
            edit.delete(
                document.uri,
                new vscode.Range(duplicateLine, 0, duplicateLine + 1, 0),
            );
        }
        return edit;
    }
    return undefined;
}

function provideCodeActions(document, range, context) {
    const actions = [];
    for (const diagnostic of context.diagnostics) {
        const rule = diagnosticCode(diagnostic);
        if (!rule) {
            continue;
        }

        const endLine = frontMatterEnd(document);
        const fixes = [];
        if (rule === "near-misses") {
            const match = diagnostic.message.match(/DoBIH #(\d+)/);
            if (match) {
                const hillId = match[1];
                fixes.push(
                    {
                        title: `Add DoBIH hill ${hillId} to hills`,
                        commandFactory: () => ({
                            command: "walksBlogLint.addHillListEntry",
                            title: `Add DoBIH hill ${hillId} to hills`,
                            arguments: [document.uri, "hills", hillId],
                        }),
                        preferred: true,
                    },
                    {
                        title: `Ignore DoBIH hill ${hillId} with hills_ignored`,
                        commandFactory: () => ({
                            command: "walksBlogLint.addHillListEntry",
                            title: `Ignore DoBIH hill ${hillId} with hills_ignored`,
                            arguments: [document.uri, "hills_ignored", hillId],
                        }),
                    },
                );
            }
        }

        if (endLine >= 0) {
            fixes.push({
                title: `Ignore ${rule} with maintenance_ignore`,
                editFactory: () => maintenanceIgnoreFix(document, endLine, rule),
            });
            if (rule === "location-warning") {
                fixes.push({
                    title: "Strip location data from this post",
                    editFactory: () => stripLocationFix(document, endLine),
                });
            }
            if (rule === "invalid-frontmatter-type") {
                const listField = diagnostic.message.match(/^`([A-Za-z0-9_-]+)` should be a YAML list,/);
                if (listField) {
                    fixes.push({
                        title: `Convert ${listField[1]} to a YAML list`,
                        editFactory: () => listFieldFix(document, endLine, listField[1]),
                    });
                }
            }
            if (rule === "distance-discrepancy") {
                fixes.push({
                    title: "Set front-matter distance to the track distance",
                    editFactory: () => distanceFromTrackFix(document, endLine, diagnostic),
                });
            }
            if (rule === "ascent-discrepancy") {
                fixes.push({
                    title: "Set ascent_m to the track ascent (metres)",
                    editFactory: () => ascentFromTrackFix(document, endLine, diagnostic),
                });
            }
            if (rule === "duration-discrepancy") {
                fixes.push({
                    title: "Set duration to the track value",
                    editFactory: () => durationFromTrackFix(document, endLine, diagnostic),
                });
            }
            if (rule === "implausible-walk-stats" &&
                diagnostic.message.includes("`moving_duration`") &&
                diagnostic.message.includes("exceeds `elapsed_duration`")) {
                fixes.push({
                    title: "Swap moving and elapsed durations",
                    editFactory: () => swapDurationFieldsFix(document, endLine),
                });
            }
            if (rule === "duplicate-tags") {
                fixes.push({
                    title: "Remove duplicate tags",
                    editFactory: () => removeDuplicateTagsFix(document, endLine),
                });
            }
        }

        for (const fix of fixes) {
            const action = new vscode.CodeAction(fix.title, vscode.CodeActionKind.QuickFix);
            action.diagnostics = [diagnostic];
            if (fix.preferred) {
                action.isPreferred = true;
            }
            if (fix.commandFactory) {
                action.command = fix.commandFactory();
            } else {
                const edit = fix.editFactory(document);
                if (!edit) {
                    continue;
                }
                action.edit = edit;
            }
            actions.push(action);
        }
    }
    return actions;
}

function activate(context) {
    const provider = vscode.languages.registerCodeActionsProvider(
        { language: "markdown", scheme: "file" },
        { provideCodeActions },
        { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] },
    );
    context.subscriptions.push(provider);
    context.subscriptions.push(
        vscode.commands.registerCommand("walksBlogLint.addHillListEntry", addHillListEntry),
    );
}

function deactivate() {}

module.exports = {
    activate,
    deactivate,
    provideCodeActions,
    addBracketedListEntry,
    nearMissFix,
    maintenanceIgnoreFix,
    stripLocationFix,
    listFieldFix,
    distanceFromTrackFix,
    ascentFromTrackFix,
    durationFromTrackFix,
    swapDurationFieldsFix,
    removeDuplicateTagsFix,
};
