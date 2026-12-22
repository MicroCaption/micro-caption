"""An applied caption style is used by later sessions, also after a restart."""
import main

STYLE = {'size': 12, 'x': 5.5, 'y': 1.68, 'w': 60, 'h': 20}


def test_applied_style_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(main, '_STYLE_FILE', str(tmp_path / 'style.json'))
    running = {'io': {'burn_in': {'size': 18, 'box': '10,75,80,17'}}}
    main._save_caption_style(running, STYLE)
    restarted = main.load_config('config/settings.yaml')
    for cfg in (running, restarted):
        burn_in = cfg['io']['burn_in']
        assert (burn_in['size'], burn_in['box']) == (12, '5.5,1.68,60.0,20.0')


def test_damaged_style_file_is_ignored(tmp_path, monkeypatch):
    path = tmp_path / 'style.json'
    path.write_text('{"size": 12')
    monkeypatch.setattr(main, '_STYLE_FILE', str(path))
    cfg = {'io': {'burn_in': {'size': 18}}}
    main._load_caption_style(cfg)
    assert cfg['io']['burn_in'] == {'size': 18}
