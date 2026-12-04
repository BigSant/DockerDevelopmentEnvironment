<?php
// The project's override sits between ModuleFrontControllerCore and FrontControllerCore: a module controller is
// analysed only when Psalm resolves this chain (the aliases are code, not stubs).
class FrontController extends FrontControllerCore
{
}
