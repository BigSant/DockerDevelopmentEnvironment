<?php
class ValidateCore
{
    public static function isUnsignedId($id)
    {
        return (string) (int) $id === (string) $id && $id >= 0;
    }
}
