
import os

from scrapy.selector import Selector

from .settings import SNAPSHOT_DIR


def build_xpath_results(selectors, file_name):
    feed_xpath = selectors[0]
    field_xpathes = selectors[1]

    snapshot_dir = os.path.realpath(SNAPSHOT_DIR)
    boundary = snapshot_dir.rstrip(os.path.sep) + os.path.sep
    fpath = os.path.realpath(os.path.join(SNAPSHOT_DIR, file_name))

    if not fpath.startswith(boundary):
        raise ValueError('Invalid file name: must stay inside %s' % snapshot_dir)

    with open(fpath, 'rb') as f:
        data = f.read()

    html = data.decode('utf-8').split('\n\n', 1)[1]

    feed_result = None
    field_results = {}

    extracted_posts = []

    success = True
    post_elems = None
    try:
        doc = Selector(text=html)
        post_elems = doc.xpath(feed_xpath)
        feed_result = {'count': len(post_elems)}

        if post_elems:
            for elem in post_elems:
                selected_required = True
                extracted_post = {}
                for field_id, xpath_required in field_xpathes.items():
                    xpath, required = xpath_required
                    if not (field_id in field_results):
                        field_results[field_id] = {}
                    xpath = xpath.strip()
                    try:
                        extracts = elem.xpath(xpath).extract()
                        if not required:
                            if extracts:
                                extracted_post[field_id] = ''.join(extracts)
                        else:
                            if not extracts:
                                selected_required = False
                            else:
                                extracted_post[field_id] = ''.join(extracts)
                    except ValueError:
                        success = False
                        field_results[field_id]['error'] = 'Invalid selector'

                if selected_required:
                    for field_id, xpath_required in field_xpathes.items():
                        xpath, required = xpath_required
                        if not required:
                            if field_id in extracted_post:
                                if 'count' in field_results[field_id]:
                                    field_results[field_id]['count'] += 1
                                else:
                                    field_results[field_id]['count'] = 1
                        else:
                            if 'count' in field_results[field_id]:
                                field_results[field_id]['count'] += 1
                            else:
                                field_results[field_id]['count'] = 1

                    extracted_posts.append(extracted_post)
            else:
                for field_id, xpath_required in field_xpathes.items():
                    xpath, required = xpath_required
                    xpath = xpath.strip()
                    try:
                        doc.xpath(xpath).extract()
                    except ValueError:
                        if not (field_id in field_results):
                            field_results[field_id] = {}
                        field_results[field_id]['error'] = 'Invalid selector'
                        success = False


    except ValueError:
        feed_result = {'error': 'Invalid selector'}
        success = False

    return [[feed_result, field_results], extracted_posts, success]
