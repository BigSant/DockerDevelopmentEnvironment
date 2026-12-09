UPDATE `${DB_PREFIX}configuration` SET `value` = '1' WHERE `name` = 'PS_SHOP_ENABLE';

UPDATE `${DB_PREFIX}configuration` SET `value` = '0' WHERE `name` = 'PS_GEOLOCATION_ENABLED';

UPDATE `${DB_PREFIX}customer` SET `email` = CONCAT('customer', `id_customer`, '@example.test'), `passwd` = '$2y$12$bQCYcla.6XY4yiuyrokaj.CRjc38RaobTV3lozaoX4W4i6E/v3D0G' WHERE `id_customer` IN (SELECT `id` FROM (SELECT c.`id_customer` AS `id` FROM `${DB_PREFIX}customer` c WHERE c.`active` = 1 AND c.`is_guest` = 0 AND c.`deleted` = 0 AND EXISTS (SELECT 1 FROM `${DB_PREFIX}address` a WHERE a.`id_customer` = c.`id_customer` AND a.`deleted` = 0) ORDER BY c.`id_customer` LIMIT 8) AS `pool_customers`);

UPDATE `${DB_PREFIX}employee` SET `email` = CONCAT('employee', `id_employee`, '@example.test'), `passwd` = '$2y$12$bQCYcla.6XY4yiuyrokaj.CRjc38RaobTV3lozaoX4W4i6E/v3D0G' WHERE `id_employee` = (SELECT `id` FROM (SELECT e.`id_employee` AS `id` FROM `${DB_PREFIX}employee` e WHERE e.`active` = 1 AND e.`id_profile` = 1 ORDER BY e.`id_employee` LIMIT 1) AS `first_employee`);

UPDATE `${DB_PREFIX}customer` SET `lastname` = CONCAT('Autotest', LEFT(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(MD5(RAND()), '0', 'g'), '1', 'h'), '2', 'i'), '3', 'j'), '4', 'k'), '5', 'l'), '6', 'm'), '7', 'n'), '8', 'o'), '9', 'p'), 16)) WHERE `id_customer` = (SELECT `id` FROM (SELECT c.`id_customer` AS `id` FROM `${DB_PREFIX}customer` c WHERE c.`active` = 1 AND c.`is_guest` = 0 AND c.`deleted` = 0 AND EXISTS (SELECT 1 FROM `${DB_PREFIX}address` a WHERE a.`id_customer` = c.`id_customer` AND a.`deleted` = 0) ORDER BY c.`id_customer` LIMIT 1) AS `first_customer`);

SET @autotest_gdpr = IF((SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND ((TABLE_NAME = '${DB_PREFIX}gdpr_approval' AND COLUMN_NAME IN ('is_mandatory', 'type')) OR (TABLE_NAME = '${DB_PREFIX}gdpr_approval_shop' AND COLUMN_NAME = 'id_gdpr_approval') OR (TABLE_NAME = '${DB_PREFIX}gdpr_approval_customer' AND COLUMN_NAME = 'id_customer'))) = 4, 'INSERT INTO `${DB_PREFIX}gdpr_approval_customer` (`id_gdpr_approval`, `id_customer`, `date_add`, `date_upd`) SELECT DISTINCT ga.`id_gdpr_approval`, fc.`id`, NOW(), NOW() FROM `${DB_PREFIX}gdpr_approval` ga JOIN `${DB_PREFIX}gdpr_approval_shop` gas ON gas.`id_gdpr_approval` = ga.`id_gdpr_approval` CROSS JOIN (SELECT c.`id_customer` AS `id` FROM `${DB_PREFIX}customer` c WHERE c.`active` = 1 AND c.`is_guest` = 0 AND c.`deleted` = 0 AND EXISTS (SELECT 1 FROM `${DB_PREFIX}address` a WHERE a.`id_customer` = c.`id_customer` AND a.`deleted` = 0) ORDER BY c.`id_customer` LIMIT 8) fc WHERE ga.`is_mandatory` = 1 AND ga.`type` = ''default'' AND NOT EXISTS (SELECT 1 FROM `${DB_PREFIX}gdpr_approval_customer` x WHERE x.`id_gdpr_approval` = ga.`id_gdpr_approval` AND x.`id_customer` = fc.`id`)', 'DO 0');
PREPARE autotest_gdpr FROM @autotest_gdpr;
EXECUTE autotest_gdpr;
DEALLOCATE PREPARE autotest_gdpr;
SET @autotest_gatoken = IF((SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '${DB_PREFIX}employee' AND COLUMN_NAME = 'gatoken') = 1, 'UPDATE `${DB_PREFIX}employee` SET `gatoken` = '''' WHERE `id_employee` = (SELECT `id` FROM (SELECT e.`id_employee` AS `id` FROM `${DB_PREFIX}employee` e WHERE e.`active` = 1 AND e.`id_profile` = 1 ORDER BY e.`id_employee` LIMIT 1) AS `first_employee`)', 'DO 0');
PREPARE autotest_gatoken FROM @autotest_gatoken;
EXECUTE autotest_gatoken;
DEALLOCATE PREPARE autotest_gatoken;
