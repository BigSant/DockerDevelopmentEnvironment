CREATE USER IF NOT EXISTS 'autotest_gate'@'%' IDENTIFIED BY '';
SET @autotest_grant = CONCAT('GRANT SELECT ON `', DATABASE(), '`.* TO ''autotest_gate''@''%''');
PREPARE autotest_grant FROM @autotest_grant;
EXECUTE autotest_grant;
DEALLOCATE PREPARE autotest_grant;
