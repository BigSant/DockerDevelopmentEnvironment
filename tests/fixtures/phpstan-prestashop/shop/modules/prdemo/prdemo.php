<?php
// The project's module: one call the target release removed, one it keeps, one only the target release has.
class PrDemo
{
    public function labels(): array
    {
        return [Tools::oldHelper(), Tools::keptHelper(), Tools::newHelper()];
    }
}
