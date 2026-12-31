#!/bin/sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
version=0.1.5
publisher=local
extension_id=walks-blog-lint
output=${1:-"$script_dir/$extension_id-$version.vsix"}

case "$output" in
    /*) ;;
    *) output="$PWD/$output" ;;
esac

tmp_dir=$(mktemp -d)
trap 'rm -rf "$tmp_dir"' EXIT HUP INT TERM

mkdir -p "$tmp_dir/extension"
cp "$script_dir/extension.js" "$script_dir/package.json" "$script_dir/README.md" "$tmp_dir/extension/"

cat > "$tmp_dir/[Content_Types].xml" <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="json" ContentType="application/json" />
  <Default Extension="js" ContentType="application/javascript" />
  <Default Extension="md" ContentType="text/markdown" />
  <Default Extension="vsixmanifest" ContentType="text/xml" />
  <Override PartName="/extension.vsixmanifest" ContentType="text/xml" />
</Types>
XML

cat > "$tmp_dir/extension.vsixmanifest" <<XML
<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="$extension_id" Version="$version" Publisher="$publisher" />
    <DisplayName>Walks Blog Lint Quick Fixes</DisplayName>
    <Description xml:space="preserve">Quick fixes for diagnostics from the walks-blog lint task.</Description>
    <Categories>Other</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="^1.85.0" />
    </Properties>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code" />
  </Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" />
  </Assets>
</PackageManifest>
XML

(cd "$tmp_dir" && zip -q -X -r "$output" '[Content_Types].xml' extension.vsixmanifest extension)
printf 'Created %s\n' "$output"
