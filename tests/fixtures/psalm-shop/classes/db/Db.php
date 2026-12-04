<?php
abstract class DbCore
{
    protected static $instance;

    public static function getInstance($master = true)
    {
        return static::$instance;
    }

    abstract public function execute($sql, $use_cache = true);

    abstract public function getValue($sql, $use_cache = true);

    abstract public function update($table, $data, $where = '', $limit = 0, $null_values = false, $use_cache = true, $add_prefix = true);
}
