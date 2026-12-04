<?php
// Known tainted flows (marked FLOW) and their safe twins (SAFE) the PrestaShop stubs must tell apart.
class PrDemoFlowsModuleFrontController extends ModuleFrontController
{
    public function initContent()
    {
        $id = Tools::getValue('id');
        $name = Tools::getValue('name');
        $db = Db::getInstance();

        $db->execute('DELETE FROM ps_demo WHERE id = ' . $id); // FLOW TaintedSql
        $db->execute('DELETE FROM ps_demo WHERE id = ' . (int) $id); // SAFE
        $db->getValue("SELECT 1 FROM ps_demo WHERE name = '" . pSQL($name) . "'"); // SAFE
        $db->update('demo', ['name' => $name], 'id = 1'); // FLOW TaintedSql
        $query = new DbQuery();
        $query->select('*')->from('demo')->where('name = "' . $name . '"'); // FLOW TaintedSql
        if (Validate::isUnsignedId($id)) {
            $db->execute('DELETE FROM ps_other WHERE id = ' . $id); // SAFE
        }
        Tools::redirect(Tools::getValue('back')); // FLOW TaintedHeader
    }

    public function displayAjaxPing()
    {
        $this->ajaxRender(Tools::getValue('q')); // FLOW TaintedHtml
        $this->ajaxRender(Tools::safeOutput(Tools::getValue('q'))); // SAFE
        shell_exec('ls ' . Tools::getValue('dir')); // FLOW TaintedShell
    }
}
