<?php
class DbQueryCore
{
    protected $query = [];

    public function select($fields)
    {
        $this->query['select'][] = $fields;
        return $this;
    }

    public function from($table, $alias = null)
    {
        $this->query['from'][] = $table;
        return $this;
    }

    public function where($restriction)
    {
        $this->query['where'][] = $restriction;
        return $this;
    }

    public function orderBy($fields)
    {
        $this->query['order'][] = $fields;
        return $this;
    }
}
