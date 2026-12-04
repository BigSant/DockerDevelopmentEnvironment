<?php
function pSQL($string, $htmlOK = false)
{
    return addslashes((string) $string);
}
