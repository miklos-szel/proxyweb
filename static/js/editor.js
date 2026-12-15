document.addEventListener('DOMContentLoaded', () => {
    const field = document.getElementById('sql');
    if (!field) return;
    // Bound before CodeMirror so Clear works even if the editor fails to load.
    document.getElementById('clearQuery').onclick = () => {
        if (window.sqlEditor) {
            window.sqlEditor.setValue('');
            window.sqlEditor.focus();
        } else {
            field.value = '';
            field.focus();
        }
    };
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
