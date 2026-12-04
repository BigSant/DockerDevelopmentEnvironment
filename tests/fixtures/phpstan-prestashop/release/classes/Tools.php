<?php
// The core of the target release: oldHelper() is gone, newHelper() is new.
class ToolsCore
{
    public static function keptHelper(): string
    {
        return 'kept';
    }

    public static function newHelper(): string
    {
        return 'new';
    }
}
