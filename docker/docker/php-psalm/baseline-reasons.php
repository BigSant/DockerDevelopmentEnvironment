<?php
/**
 * Every accepted issue in the project's Psalm baseline carries a reason: a `<!-- reason: ... -->` comment right
 * before its <code> entry. Psalm reads the baseline without the comments and writes it without them, so:
 *
 *   merge <previous> <generated> <output>  the newly generated baseline with each entry's reason from the previous
 *                                          one (same file, issue type and code); a new entry gets "reason: TODO"
 *   check <baseline>                       lists the entries without a reason (or TODO); exit 1 when there are any
 */

const MARK = 'reason:';

function load(string $file): DOMDocument
{
    $document = new DOMDocument();
    $document->preserveWhiteSpace = false;
    if (!is_file($file) || !$document->load($file, LIBXML_NONET)) {
        fwrite(STDERR, "[error] cannot read the baseline $file\n");
        exit(2);
    }

    return $document;
}

/** @return iterable<array{0: string, 1: string, 2: DOMElement}> [file, issue type, <code>] */
function entries(DOMDocument $document): iterable
{
    foreach ($document->getElementsByTagName('file') as $file) {
        foreach ($file->childNodes as $issue) {
            if (!$issue instanceof DOMElement) {
                continue;
            }
            foreach ($issue->getElementsByTagName('code') as $code) {
                yield [$file->getAttribute('src'), $issue->tagName, $code];
            }
        }
    }
}

function key_of(string $file, string $issue, DOMElement $code): string
{
    return $file . "\0" . $issue . "\0" . trim($code->textContent);
}

/** The reason comment right before a <code> entry, or null. */
function reason(DOMElement $code): ?string
{
    for ($node = $code->previousSibling; $node; $node = $node->previousSibling) {
        if ($node instanceof DOMComment) {
            $text = trim($node->data);
            return strpos($text, MARK) === 0 ? trim(substr($text, strlen(MARK))) : null;
        }
        if ($node instanceof DOMElement) {
            return null;
        }
    }

    return null;
}

$command = $argv[1] ?? '';
if ($command === 'merge' && count($argv) === 5) {
    $known = [];
    if (is_file($argv[2])) {
        foreach (entries(load($argv[2])) as [$file, $issue, $code]) {
            $text = reason($code);
            if ($text !== null && $text !== '' && $text !== 'TODO') {
                $known[key_of($file, $issue, $code)] = $text;
            }
        }
    }
    $generated = load($argv[3]);
    $kept = $new = 0;
    foreach (iterator_to_array(entries($generated), false) as [$file, $issue, $code]) {
        $text = $known[key_of($file, $issue, $code)] ?? null;
        $text === null ? ++$new : ++$kept;
        $code->parentNode->insertBefore($generated->createComment(' ' . MARK . ' ' . ($text ?? 'TODO') . ' '), $code);
    }
    $generated->formatOutput = true;
    $xml = $generated->saveXML();
    if ($xml === false || file_put_contents($argv[4], $xml) !== strlen($xml)) {
        fwrite(STDERR, "[error] Could not write the Psalm baseline\n");
        exit(2);
    }
    echo "[baseline] $kept entries kept their reason, $new new entries need one (reason: TODO)\n";
    exit(0);
}
if ($command === 'check' && count($argv) === 3) {
    if (!is_file($argv[2])) {
        exit(0);
    }
    $missing = [];
    foreach (entries(load($argv[2])) as [$file, $issue, $code]) {
        $text = reason($code);
        if ($text === null || $text === '' || $text === 'TODO') {
            $missing[] = "  $file: $issue: " . preg_replace('/\s+/', ' ', trim($code->textContent));
        }
    }
    if ($missing) {
        echo '[baseline] ' . count($missing) . " accepted issues have no reason; write one as <!-- reason: ... --> before"
            . " each <code> in the baseline:\n" . implode("\n", $missing) . "\n";
        exit(1);
    }
    exit(0);
}
fwrite(STDERR, "Usage: baseline-reasons.php merge <previous> <generated> <output> | check <baseline>\n");
exit(2);
