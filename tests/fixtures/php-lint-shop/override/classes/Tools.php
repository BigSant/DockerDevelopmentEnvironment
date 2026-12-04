<?php
class Tools extends ToolsCore
{
    public static function prdemoSlug(string $value): string
    {
        return strtolower(trim($value));
    }
}
