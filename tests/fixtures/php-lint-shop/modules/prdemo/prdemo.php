<?php
// A fixture of make php-lint (tests/test_php_lint.py): the findings are asserted there by file and rule.
class PrDemo
{
    // Deprecated since PHP 8.0 (php -l and PHPCompatibility warn): an optional parameter before a required one.
    public function label($prefix = '', $name)
    {
        return $prefix . $name;
    }
}
