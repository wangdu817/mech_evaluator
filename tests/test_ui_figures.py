from PIL import Image
from streamlit.testing.v1 import AppTest


def gallery_app(directory):
    from pyteck.respecth.ui_figures import render_saved_figures
    render_saved_figures(directory)


def test_single_image_default_and_bounded_gallery(tmp_path):
    for name in ('set1', 'set2', 'set3'):
        Image.new('RGB', (1600, 800), 'white').save(tmp_path / f'{name}.png')
    at = AppTest.from_function(gallery_app, args=(str(tmp_path),), default_timeout=30).run()
    assert not at.exception
    assert len(at.image) == 1
    assert at.radio[0].value == '单张查看'
    at.radio[0].set_value('全部图表').run()
    assert len(at.image) == 3
    assert len(at.get('progress'))==1
    assert at.get('progress')[0].proto.value==100
    assert at.radio[0].value == '全部图表'
    at.number_input[0].set_value(2).run()
    assert len(at.image) == 3
    at.radio[0].set_value('单张查看').run()
    assert not at.exception
    assert len(at.image) == 1
    assert len(at.get('progress'))==0
    at.selectbox[0].select(tmp_path / 'set3.png').run()
    assert len(at.image) == 1
    assert at.selectbox[0].value.name == 'set3.png'
    at.radio[0].set_value('全部图表').run()
    assert len(at.image) == 3
    for preview in (tmp_path / '.previews').glob('*.png'):
        with Image.open(preview) as image:
            assert max(image.size) <= 1400


def test_one_bad_image_does_not_hide_remaining_figures(tmp_path):
    (tmp_path / 'bad.png').write_text('invalid image')
    Image.new('RGB', (20, 20), 'white').save(tmp_path / 'good.png')
    at = AppTest.from_function(gallery_app, args=(str(tmp_path),), default_timeout=30).run()
    at.radio[0].set_value('全部图表').run()
    assert not at.exception
    assert len(at.image) == 1
    assert 'bad.png' in at.warning[0].value


def test_refresh_keeps_the_selected_image_from_serialized_state(tmp_path):
    for name in ['first','last']:
        Image.new('RGB',(20,20),'white').save(tmp_path/(name+'.png'))
    app = AppTest.from_function(gallery_app,args=(str(tmp_path),),default_timeout=30)
    app.session_state['figure_gallery_source'] = str(tmp_path.resolve())
    app.session_state['figure_display_mode'] = '单张查看'
    app.session_state['figure_preview_file'] = str(tmp_path/'last.png')
    app.run()
    assert not app.exception
    assert app.selectbox(key='figure_preview_file').value == tmp_path/'last.png'



def test_gallery_page_loads_at_most_twelve(tmp_path):
    for i in range(14):
        Image.new('RGB', (20, 20), 'white').save(tmp_path / f'{i:02}.png')
    at = AppTest.from_function(gallery_app, args=(str(tmp_path),), default_timeout=30).run()
    at.radio[0].set_value('缩略图分页').run()
    assert not at.exception
    assert len(at.image) == 12
    at.number_input(key='figure_gallery_page').set_value(2).run()
    assert not at.exception
    assert len(at.image) == 2


def test_gallery_uses_dataset_names_for_current_and_earlier_metadata(tmp_path):
    import json
    from pyteck.respecth.ui_figures import figure_titles
    for name in ['species-content-id', 'ignition-temperature-group-001', 'composite-hash']:
        Image.new('RGB', (20,20), 'white').save(tmp_path/(name+'.png'))
    records = [
        {'figure':'species-content-id', 'source':str(tmp_path/'数据集A.xml')},
        {'figure':'ignition-temperature-group-001', 'sets':[['0123456789abcdef-数据集B','dg1']]},
        {'figure':'composite-hash', 'dataset_names':['数据集A','数据集B'], 'composite':True, 'name':'压力对比'},
    ]
    (tmp_path/'figure_sources.json').write_text(json.dumps(records), encoding='utf-8')
    titles = figure_titles(tmp_path)
    assert titles['species-content-id'] == '数据集A'
    assert titles['ignition-temperature-group-001'] == '数据集B'
    assert titles['composite-hash'] == '数据集A + 数据集B · 压力对比'
    app = AppTest.from_function(gallery_app, args=(str(tmp_path),), default_timeout=30).run()
    assert not app.exception
    assert set(app.selectbox(key='figure_preview_file').options) == set(titles.values())
