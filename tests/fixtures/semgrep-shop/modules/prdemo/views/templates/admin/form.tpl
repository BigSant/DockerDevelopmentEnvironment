<div>{$name}</div>{* expect: smarty-unescaped-admin-output *}
<div>{$name|escape:'html':'UTF-8'}</div>
<div>{$count|intval}</div>
<div>{$html nofilter}</div>{* expect: smarty-nofilter *}
<a onclick="go('{$url|escape:'htmlall':'UTF-8'}')">x</a>{* expect: smarty-html-escape-in-javascript *}
<script>{* expect: smarty-html-escape-in-javascript *}
  var label = '{$label|escape:'html':'UTF-8'}';
  var safe = '{$label|escape:'javascript':'UTF-8'}';
</script>
