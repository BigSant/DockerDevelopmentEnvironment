<?php
// Removed in PHP 8.0 (PHPCompatibility errors for 8.x, nothing for 7.4 but deprecation warnings).
function prdemo_first(array $values)
{
    $pair = each($values);

    return $pair ? $pair['value'] : null;
}
