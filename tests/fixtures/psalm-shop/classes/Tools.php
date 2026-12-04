<?php
// A PrestaShop-shaped core for the php-psalm image test: just enough of the real classes.
class ToolsCore
{
    public static function getValue($key, $default_value = false)
    {
        return isset($_POST[$key]) ? $_POST[$key] : (isset($_GET[$key]) ? $_GET[$key] : $default_value);
    }

    public static function redirect($url, $base_uri = '/', $link = null, $headers = null)
    {
        header('Location: ' . $url);
        exit;
    }

    public static function safeOutput($string, $html = false)
    {
        return htmlentities((string) $string, ENT_QUOTES, 'utf-8');
    }

    public static function strtolower($str)
    {
        return mb_strtolower($str, 'UTF-8');
    }

    public static function isSubmit($submit)
    {
        return isset($_POST[$submit]) || isset($_GET[$submit]);
    }
}
