<?php
// The image test's expectations: "expect: <rule>" marks a finding on that line; every other line must stay clean.
class PrDemoFlowsModuleFrontController extends ModuleFrontController
{
    public function initContent()
    {
        $id = Tools::getValue('id');
        $name = Tools::getValue('name');
        $db = Db::getInstance();
        $db->execute('DELETE FROM ps_x WHERE id = ' . $id); // expect: sql-request-data
        $db->execute('DELETE FROM ps_x WHERE id = ' . (int) $id);
        Db::getInstance()->getRow("SELECT * FROM x WHERE name = '" . pSQL($name) . "'");
        $sql = 'SELECT 1 FROM x WHERE n = ' . $name;
        $db->getValue($sql); // expect: sql-request-data
        $db->update('x', ['name' => $name], 'id = 1'); // expect: sql-request-data
        $q = new DbQuery();
        $q->where('name = "' . $name . '"'); // expect: sql-request-data
        $db->executeS('SELECT * FROM x ORDER BY ' . pSQL(Tools::getValue('orderBy'))); // expect: sql-unquoted-context
        $db->executeS('SELECT * FROM x WHERE id IN (' . pSQL(Tools::getValue('ids')) . ')'); // expect: sql-unquoted-context
        $q->orderBy(pSQL(Tools::getValue('o'))); // expect: sql-unquoted-context
        if (Validate::isUnsignedId($id)) {
            $db->execute('DELETE FROM ps_y WHERE id = ' . $id);
        }
        $other = $this->computeSomething();
        $db->execute('DELETE FROM ps_z WHERE id = ' . $other); // expect: sql-concat-unescaped
        $db->execute('DELETE FROM ' . _DB_PREFIX_ . 'z WHERE id = ' . (int) $other);
        $count = (int) $this->computeSomething();
        $db->execute('DELETE FROM ps_z WHERE id = ' . $count);
        Tools::redirect(Tools::getValue('back')); // expect: open-redirect
        Tools::redirect($this->context->link->getPageLink('index', true, null, ['q' => Tools::getValue('q')]));
        header('Location: ' . $_GET['u']); // expect: open-redirect
        $o = unserialize(Tools::getValue('data')); // expect: unserialize-request-data
        $c = file_get_contents(_PS_ROOT_DIR_ . '/' . Tools::getValue('f')); // expect: file-path-request-data
        $c = file_get_contents(_PS_ROOT_DIR_ . '/' . basename(Tools::getValue('f')));
        move_uploaded_file($_FILES['f']['tmp_name'], '/up/' . $_FILES['f']['name']); // expect: file-path-request-data
        $ch = curl_init(Tools::getValue('url')); // expect: ssrf-request-data
        if (Tools::getValue('token') != Configuration::get('X_TOKEN')) { die; } // expect: token-compare-not-constant-time
        $token = Tools::getValue('token');
        if ($token !== $this->module->secret) { die; } // expect: token-compare-not-constant-time
        if ($token === '') { die; }
        if ($token->getType() == Token::TYPE_FUNCTION) { die; }
        if (hash_equals((string) $expected, (string) $token)) { die; }
        $action = Tools::getValue('action');
        $this->{'process' . Tools::toCamelCase($action)}(); // expect: request-method-dispatch
    }
}
