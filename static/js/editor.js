document.addEventListener('DOMContentLoaded', () => {
    const field = document.getElementById('sql');
    const form = field.form;
    const run = () => form.requestSubmit();
    const editor = window.sqlEditor = CodeMirror.fromTextArea(field, {
        lineNumbers: true, mode: 'text/x-mysql', screenReaderLabel: 'SQL query',
        theme: document.documentElement.dataset.bsTheme === 'dark' ? 'material-darker' : 'default',
        extraKeys: {'Ctrl-Enter': run, 'Cmd-Enter': run, 'Tab': false, 'Shift-Tab': false}
    });
    editor.setSize('100%', 180);
    editor.on('change', () => editor.save());
    field.addEventListener('queryLoaded', () => {
        editor.setValue(field.value);
        requestAnimationFrame(() => { editor.refresh(); editor.focus(); });
    });
    new ResizeObserver(() => editor.refresh()).observe(document.getElementById('sqlEditorCollapse'));
    document.getElementById('clearQuery').onclick = () => {
        editor.setValue('');
        editor.focus();
    };
    document.getElementById('formatQuery').onclick = () => {
        try {
            const formatted = sqlFormatter.format(editor.getValue(), {language: 'mysql'});
            editor.setValue(formatted);
            editor.focus();
        } catch {
            showNotification('Could not format this statement. Your SQL is unchanged.', 'warning');
        }
    };
});
