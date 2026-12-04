"""Metadata-only XLSX command on an already authorised PC path."""

from .claw_pc_document_read import PC_DOCUMENT_RESPONSE_MAX_BYTES


def xlsx_sheet_list_lines(source_max_bytes: int | None) -> list[str]:
    # The caller has checked the approved root and every reparse point.
    guard = []
    if source_max_bytes is not None:
        if type(source_max_bytes) is not int or source_max_bytes < 1:
            raise ValueError("invalid document source limit")
        guard = [
            f"if($size -gt [int64]{source_max_bytes}){{",
            '  \'{"ok":false,"error":"source_limit_exceeded"}\'',
            "  return",
            "}",
        ]
    return guard + _SCRIPT.replace(
        "__RESPONSE_BYTES__", str(PC_DOCUMENT_RESPONSE_MAX_BYTES)
    ).splitlines()


_SCRIPT = r"""
$zip=$null
$stream=$null
$failure='xlsx_invalid_archive'
try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction Stop
    $stream=[IO.File]::OpenRead($path)
    $magic=New-Object byte[] 8
    $n=$stream.Read($magic,0,$magic.Length)
    if($n -eq 8 -and [BitConverter]::ToString($magic) -eq 'D0-CF-11-E0-A1-B1-1A-E1'){
        '{"ok":false,"error":"xlsx_encrypted_or_legacy"}'
        return
    }
    $stream.Dispose()
    $stream=$null
    $zip=[IO.Compression.ZipFile]::OpenRead($path)
    $settings=New-Object Xml.XmlReaderSettings
    $settings.DtdProcessing=[Xml.DtdProcessing]::Prohibit
    $settings.XmlResolver=$null
    $settings.CloseInput=$true

    function Read-MetadataXml([string]$name) {
        $entry=$zip.GetEntry($name)
        if($null -eq $entry){throw 'missing workbook metadata'}
        $reader=[Xml.XmlReader]::Create($entry.Open(),$settings)
        try {
            $doc=New-Object Xml.XmlDocument
            $doc.XmlResolver=$null
            $doc.Load($reader)
            return ,$doc
        } finally {$reader.Dispose()}
    }
    function Read-Dimension([string]$name) {
        $entry=$zip.GetEntry($name)
        if($null -eq $entry){throw 'missing worksheet'}
        $reader=[Xml.XmlReader]::Create($entry.Open(),$settings)
        try {
            $root=$false
            while($reader.Read()){
                if($reader.NodeType -ne [Xml.XmlNodeType]::Element){continue}
                if($reader.Depth -eq 0){
                    if($reader.LocalName -cne 'worksheet'){throw 'invalid worksheet'}
                    $root=$true
                }
                if($reader.Depth -eq 1 -and $reader.LocalName -ceq 'dimension'){
                    $ref=$reader.GetAttribute('ref')
                    if($ref -cmatch '^[A-Z]{1,3}[1-9][0-9]{0,6}(:[A-Z]{1,3}[1-9][0-9]{0,6})?$'){
                        return $ref
                    }
                    return '알 수 없음'
                }
                # Dimension precedes sheetData. Never visit any cell.
                if($reader.Depth -eq 1 -and $reader.LocalName -ceq 'sheetData'){break}
            }
            if(-not $root){throw 'missing worksheet root'}
            return '알 수 없음'
        } finally {$reader.Dispose()}
    }

    $failure='xlsx_invalid_workbook'
    $workbook=Read-MetadataXml 'xl/workbook.xml'
    $rels=Read-MetadataXml 'xl/_rels/workbook.xml.rels'
    $nodes=$workbook.SelectNodes("/*[local-name()='workbook']/*[local-name()='sheets']/*[local-name()='sheet']")
    if($nodes.Count -eq 0){throw 'missing sheets'}
    $map=@{}
    foreach($rel in $rels.SelectNodes("/*[local-name()='Relationships']/*[local-name()='Relationship']")){
        $id=$rel.GetAttribute('Id')
        if($map.ContainsKey($id)){throw 'duplicate relationship'}
        $map[$id]=$rel
    }
    $sheets=New-Object 'System.Collections.Generic.List[object]'
    foreach($sheet in $nodes){
        $name=$sheet.GetAttribute('name')
        $id=$sheet.GetAttribute('id','http://schemas.openxmlformats.org/officeDocument/2006/relationships')
        if(-not $id){$id=$sheet.GetAttribute('id','http://purl.oclc.org/ooxml/officeDocument/relationships')}
        if(-not $name -or -not $id -or -not $map.ContainsKey($id)){throw 'missing sheet metadata'}
        $rel=$map[$id]
        if($rel.GetAttribute('TargetMode') -eq 'External'){throw 'external sheet'}
        $target=$rel.GetAttribute('Target')
        $kind=$rel.GetAttribute('Type')
        $range='알 수 없음'
        if($kind.EndsWith('/worksheet')){
            # Only worksheet members: never sharedStrings or another ZIP part.
            $target=$target.TrimStart('/')
            if(-not $target.StartsWith('xl/')){$target='xl/'+$target}
            if($target -cnotmatch '^xl/worksheets/[A-Za-z0-9_.-]+\.xml$'){throw 'invalid sheet target'}
            $failure='xlsx_sheet_unreadable'
            $range=Read-Dimension $target
            $failure='xlsx_invalid_workbook'
        } elseif(-not $kind.EndsWith('/chartsheet')){
            throw 'unsupported sheet type'
        }
        $sheets.Add([ordered]@{name=$name;range=$range})
    }
    $reply=ConvertTo-Json -InputObject ([ordered]@{ok=$true;unit='sheets';size_bytes=$size;sheets=@($sheets.ToArray())}) -Compress -Depth 5
    if([Text.Encoding]::UTF8.GetByteCount($reply) -gt __RESPONSE_BYTES__){
        '{"ok":false,"error":"response_bytes_limit"}'
    }else{$reply}
} catch {
    if($_.Exception.Message -match 'encrypt|password'){$failure='encrypted'}
    ConvertTo-Json -InputObject @{ok=$false;error=$failure} -Compress
} finally {
    if($zip){$zip.Dispose()}
    if($stream){$stream.Dispose()}
}
"""