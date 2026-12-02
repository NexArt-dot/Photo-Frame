import yaml
import os
import time
import logging
import locale
import uuid
from PhotoFrame import geo_reverse, image_cache
from PhotoFrame.log_policy import BoundedFileHandler

DEFAULT_CONFIGFILE = "~/PhotoFrame/PhotoFrame_data/config/configuration.yaml"
DEFAULT_CONFIG = {
    'viewer': {
        'blur_amount': 12,
        'blur_zoom': 1.0,
        'blur_edges': False,
        'edge_alpha': 0.5,
        'fps': 20.0,
        'background': [0.2, 0.2, 0.3, 1.0],
        'blend_type': "blend",  # {"blend":0.0, "burn":1.0, "bump":2.0}
        'font_file': '~/PhotoFrame/PhotoFrame_data/data/fonts/NotoSans-Regular.ttf',
        'shader': '~/PhotoFrame/PhotoFrame_data/data/shaders/blend_new',
        'show_text_fm': '%b %d, %Y',
        'show_text_tm': 20.0,
        'show_text_sz': 40,
        'show_text': "name location",
        'text_justify': 'L',
        'text_bkg_hgt': 0.25,
        'text_opacity': 1.0,
        'text_hgt_offset_pct': 8.0,
        'fit': False,
        'video_fit_display': True,
        'video_enable_audio': False,
        'kenburns': False,
        'display_x': 0,
        'display_y': 0,
        'display_w': None,
        'display_h': None,
        'display_power': 2,
        'use_glx': False,                          # default=False. Set to True on linux with xserver running
        'use_sdl2': True,
        'test_key': 'test_value',
        'mat_images': True,
        'mat_type': None,
        'outer_mat_color': None,
        'inner_mat_color': None,
        'outer_mat_border': 75,
        'inner_mat_border': 40,
        'inner_mat_use_texture': False,
        'outer_mat_use_texture': True,
        'mat_resource_folder': '~/PhotoFrame/PhotoFrame_data/data/mat',
        'show_clock': False,
        'clock_justify': "R",
        'clock_text_sz': 120,
        'clock_format': "%I:%M",
        'clock_opacity': 1.0,
        'clock_top_bottom': "T",
        'clock_wdt_offset_pct': 3.0,
        'clock_hgt_offset_pct': 3.0,
        'menu_text_sz': 40,
        'menu_autohide_tm': 10.0,
        'geo_suppress_list': [],
    },
    'model': {

        'pic_dir': '~/PhotoFrame/Pictures',
        'no_files_img': '~/PhotoFrame/PhotoFrame_data/data/no_pictures.jpg',
        'follow_links': False,
        'subdirectory': '',
        'recent_n': 3,
        'reshuffle_num': 1,
        'time_delay': 200.0,
        'fade_time': 10.0,
        'shuffle': True,
        'sort_cols': 'fname ASC',
        'load_geoloc': True,
        'locale': 'en_US.utf8',
        'key_list': [['tourism', 'amenity', 'isolated_dwelling'],
                     ['suburb', 'village'],
                     ['city', 'county'],
                     ['region', 'state', 'province'],
                     ['country']],
        'geo_key': 'this_needs_to@be_changed',  # use your email address
        'db_file': '~/PhotoFrame/PhotoFrame_data/data/PhotoFrame.db3',
        'portrait_pairs': False,
        'update_interval': 2.0,
        'log_level': 'WARNING',
        'log_file': '',
        'location_filter': '',
        'tags_filter': '',
    },
    'http': {
        'use_http': False,
        'path': '~/PhotoFrame/PhotoFrame_data/html',
        'port': 9000,
        'use_ssl': False,
        'keyfile': "/path/to/key.pem",
        'certfile': "/path/to/fullchain.pem"
    },
}


class Pic:  # TODO could this be done more elegantly with namedtuple

    def __init__(self, fname, last_modified, file_id, orientation=1, exif_datetime=0,
                 f_number=0, exposure_time=None, iso=0, focal_length=None,
                 make=None, model=None, lens=None, rating=None, latitude=None,
                 longitude=None, width=0, height=0, is_portrait=0, location=None, title=None,
                 caption=None, tags=None, folder_name=None):
        self.fname = fname
        self.last_modified = last_modified
        self.file_id = file_id
        self.orientation = orientation
        self.exif_datetime = exif_datetime
        self.f_number = f_number
        self.exposure_time = exposure_time
        self.iso = iso
        self.focal_length = focal_length
        self.make = make
        self.model = model
        self.lens = lens
        self.rating = rating
        self.latitude = latitude
        self.longitude = longitude
        self.width = width
        self.height = height
        self.is_portrait = is_portrait
        self.location = location
        self.tags = tags
        self.caption = caption
        self.title = title
        self.folder_name = folder_name


class Model:

    def __init__(self, configfile=DEFAULT_CONFIGFILE):
        self.__logger = logging.getLogger("model.Model")
        self.__logger.debug('creating an instance of Model')
        self.__config = DEFAULT_CONFIG
        self.__last_file_change = 0.0
        configfile = os.path.expanduser(configfile)
        self.__configfile = configfile
        self.__logger.info("Open config file: %s:", configfile)
        with open(configfile, 'r') as stream:
            try:
                conf = yaml.safe_load(stream)
                for section in ['viewer', 'model', 'http']:
                    self.__config[section] = {**DEFAULT_CONFIG[section], **conf[section]}

            except yaml.YAMLError as exc:
                self.__logger.error("Can't parse yaml config file %s (%s)", configfile, type(exc).__name__)
        root_logger = logging.getLogger()
        level = getattr(logging, self.get_model_config()['log_level'].upper(), logging.WARNING)
        root_logger.setLevel(level)
        log_file = self.get_model_config()['log_file']
        if log_file != '':
            filehandler = BoundedFileHandler(log_file)
            for hdlr in root_logger.handlers[:]:  # remove the existing file handlers
                if isinstance(hdlr, logging.FileHandler):
                    root_logger.removeHandler(hdlr)
                    hdlr.close()
            root_logger.addHandler(filehandler)      # set the new handler

        self.__file_list = []  # this is now a list of tuples i.e (file_id1,) or (file_id1, file_id2)
        self.__invalidate_playlist()
        self.__number_of_files = 0  # this is shortcut for len(__file_list)
        self.__reload_files = True
        self.__file_index = 0  # pointer to next position in __file_list
        self.__library_start_id = None
        self.__current_pics = (None, None)  # this hold a tuple of (pic, None) or two pic objects if portrait pairs
        self.__num_run_through = 0
        self.__just_reloaded = False  # Flag to indicate file list was just reloaded

        model_config = self.get_model_config()  # alias for brevity as used several times below
        try:
            locale.setlocale(locale.LC_TIME, model_config['locale'])
        except Exception:
            self.__logger.error("error trying to set locale to {}".format(model_config['locale']))
        self.__pic_dir = os.path.expanduser(model_config['pic_dir'])
        self.__subdirectory = os.path.expanduser(model_config['subdirectory'])
        self.__load_geoloc = model_config['load_geoloc']
        self.__geo_reverse = geo_reverse.GeoReverse(model_config['geo_key'],
                                                    key_list=self.get_model_config()['key_list'])
        self.__image_cache = image_cache.ImageCache(self.__pic_dir,
                                                    model_config['follow_links'],
                                                    os.path.expanduser(model_config['db_file']),
                                                    self.__geo_reverse,
                                                    model_config['update_interval'],
                                                    model_config['portrait_pairs'])
        self.__deleted_pictures = model_config.get('deleted_pictures', '~/DeletedPictures')
        self.__no_files_img = os.path.expanduser(model_config['no_files_img'])
        self.__sort_cols = model_config['sort_cols']
        self.__col_names = None
        # init where clauses through setters
        self.__where_clauses = {}
        self.location_filter = model_config['location_filter']
        self.tags_filter = model_config['tags_filter']

    def get_viewer_config(self):
        return self.__config['viewer']

    def get_model_config(self):
        return self.__config['model']

    def get_configfile(self):
        return self.__configfile

    def get_http_config(self):
        if 'auth' in self.__config['http'] and self.__config['http']['auth'] and self.__config['http']['password'] is None:
            http_parent = os.path.abspath(os.path.join(self.__config['http']['path'], os.pardir))
            password_path = os.path.join(http_parent, 'basic_auth.txt')
            if not os.path.exists(password_path):
                new_password = self.__generate_random_string(64)
                with open(password_path, "w") as f:
                    f.write(new_password)
            with open(password_path, "r") as f:
                password = f.read()
                self.__config['http']['password'] = password
        return self.__config['http']

    @property
    def fade_time(self):
        return self.__config['model']['fade_time']

    @fade_time.setter
    def fade_time(self, time):
        self.__config['model']['fade_time'] = time

    @property
    def time_delay(self):
        return self.__config['model']['time_delay']

    @time_delay.setter
    def time_delay(self, time):
        self.__config['model']['time_delay'] = time

    @property
    def subdirectory(self):
        return self.__subdirectory

    @subdirectory.setter
    def subdirectory(self, dir):
        _, root = os.path.split(self.__pic_dir)
        actual_dir = root
        if self.subdirectory != '':
            actual_dir = self.subdirectory
        if actual_dir != dir:
            if root == dir:
                self.__subdirectory = ''
            else:
                self.__subdirectory = dir
            self.__logger.info("Set subdirectory to: %s", self.__subdirectory)
            self.__reload_files = True

    @property
    def EXIF_TO_FIELD(self):  # bit convoluted TODO hold in config? not really configurable
        return self.__image_cache.EXIF_TO_FIELD

    @property
    def update_interval(self):
        return self.__config['model']['update_interval']

    @property
    def shuffle(self):
        return self.__config['model']['shuffle']

    @shuffle.setter
    def shuffle(self, val: bool):
        self.__config['model']['shuffle'] = val  # TODO should this be altered in config?
        self.__reload_files = True

    @property
    def location_filter(self):
        return self.__config['model']['location_filter']

    @location_filter.setter
    def location_filter(self, val):
        self.__config['model']['location_filter'] = val
        if len(val) > 0:
            self.set_where_clause("location_filter", self.__build_filter(val, "location"))
        else:
            self.set_where_clause("location_filter")  # remove from where_clause
        self.__reload_files = True

    @property
    def tags_filter(self):
        return self.__config['model']['tags_filter']

    @tags_filter.setter
    def tags_filter(self, val):
        self.__config['model']['tags_filter'] = val
        if len(val) > 0:
            self.set_where_clause("tags_filter", self.__build_filter(val, "tags"))
        else:
            self.set_where_clause("tags_filter")  # remove from where_clause
        self.__reload_files = True

    def __build_filter(self, val, field):
        if val.count("(") != val.count(")"):
            return None  # this should clear the filter and not raise an error
        val = val.replace(";", "").replace("'", "").replace("%", "").replace('"', '')  # SQL scrambling
        tokens = ("(", ")", "AND", "OR", "NOT")  # now copes with NOT
        val_split = val.replace("(", " ( ").replace(")", " ) ").split()  # so brackets not joined to words
        filter = []
        last_token = ""
        for s in val_split:
            s_upper = s.upper()
            if s_upper in tokens:
                if s_upper in ("AND", "OR"):
                    if last_token in ("AND", "OR"):
                        return None  # must have a non-token between
                    last_token = s_upper
                filter.append(s)
            else:
                if last_token is not None:
                    filter.append("{} LIKE '%{}%'".format(field, s))
                else:
                    filter[-1] = filter[-1].replace("%'", " {}%'".format(s))
                last_token = None
        return "({})".format(" ".join(filter))  # if OR outside brackets will modify the logic of rest of where clauses

    def set_where_clause(self, key, value=None):
        # value must be a string for later join()
        if (value is None or len(value) == 0):
            if key in self.__where_clauses:
                self.__where_clauses.pop(key)
            return
        self.__where_clauses[key] = value

    def pause_looping(self, val):
        self.__image_cache.pause_looping(val)

    def stop_image_chache(self):
        self.__image_cache.stop()

    def purge_files(self):
        self.__image_cache.purge_files()

    def update_image_cache(self, *, force=False):
        """Immediately run one image cache scan cycle (blocks until done)."""
        return self.__image_cache.update_cache(force=force)

    def set_follow_links(self, value):
        self.__image_cache.set_follow_links(value)

    def get_directory_list(self):
        _, root = os.path.split(self.__pic_dir)
        actual_dir = root
        if self.subdirectory != '':
            actual_dir = self.subdirectory
        follow_links = self.get_model_config()['follow_links']
        subdir_list = next(os.walk(self.__pic_dir, followlinks=follow_links))[1]
        subdir_list[:] = [d for d in subdir_list if not d[0] == '.']
        if not follow_links:
            subdir_list[:] = [d for d in subdir_list if not os.path.islink(self.__pic_dir + '/' + d)]
        subdir_list.insert(0, root)
        return actual_dir, subdir_list

    def force_reload(self):
        self.__reload_files = True

    def was_just_reloaded(self):
        """Check if file list was just reloaded - for viewer to clear textures"""
        return self.__just_reloaded
        
    def reset_reload_flag(self):
        """Reset the just reloaded flag after viewer has processed it"""
        self.__just_reloaded = False

    def set_next_file_to_previous_file(self):
        self.__refresh_cached_playlist()
        if self.__number_of_files:
            self.__file_index = (self.__file_index - 2) % self.__number_of_files

    def __refresh_cached_playlist(self):
        if self.__image_cache.has_cache_changed():
            self.__image_cache.reset_cache_changed_flag()
            if not self.__reload_files:
                self.__get_files(preserve_position=True)

    def get_next_file(self):
        missing_images = 0
        self.__refresh_cached_playlist()

        # loop until we acquire a valid image set
        while True:
            pic1 = None
            pic2 = None

            # Reload the playlist if requested
            if self.__reload_files:
                for _i in range(5):  # give image_cache chance on first load if a large directory
                    self.__get_files()
                    missing_images = 0
                    if self.__number_of_files > 0:
                        break
                    time.sleep(0.5)

            if self.__library_start_id is not None:
                self.__file_index = next(
                    (index for index, file_set in enumerate(self.__file_list)
                     if self.__library_start_id in file_set),
                    self.__file_index,
                )
                self.__library_start_id = None

            # If we don't have any files to show, prepare the "no images" image
            # Also, set the reload_files flag so we'll check for new files on the next pass...
            if self.__number_of_files == 0 or missing_images >= self.__number_of_files:
                pic1 = Pic(self.__no_files_img, 0, 0)
                self.__reload_files = True
                break

            # If we've displayed all images...
            #   If it's time to shuffle, set a flag to do so
            #   Loop back, which will reload and shuffle if necessary
            if self.__file_index == self.__number_of_files:
                self.__num_run_through += 1
                if self.shuffle and self.__num_run_through >= self.get_model_config()['reshuffle_num']:
                    self.__reload_files = True
                self.__file_index = 0
                continue

            # Load the current image set
            file_ids = self.__file_list[self.__file_index]
            pic_row = self.__image_cache.get_file_info(file_ids[0])
            pic1 = Pic(**pic_row) if pic_row is not None else None
            if len(file_ids) == 2:
                pic_row = self.__image_cache.get_file_info(file_ids[1])
                pic2 = Pic(**pic_row) if pic_row is not None else None

            if not pic1 and pic2:
                pic1, pic2 = pic2, pic1

            # Increment the image index for next time
            self.__file_index += 1

            # If pic1 is valid here, everything is OK. Break out of the loop and return the set
            if pic1:
                break

            # Here, pic1 is undefined. That's a problem. Loop back and get another image set.
            # Track the number of times we've looped back so we can abort if we don't have *any* images to display
            missing_images += 1

        self.__current_pics = (pic1, pic2)
        return self.__current_pics

    def peek_next_file_paths(self):
        """Return the next slide's paths without advancing or recording a display."""
        file_list = self.__file_list
        if self.__reload_files or not file_list:
            return ()
        index = self.__file_index
        if index >= len(file_list):
            if self.shuffle and self.__num_run_through + 1 >= self.get_model_config()['reshuffle_num']:
                return ()
            index = 0
        file_ids = file_list[index]
        paths = self.__image_cache.get_file_paths(file_ids)
        return tuple(paths.get(file_id) for file_id in file_ids)

    def get_number_of_files(self):
        return sum(
                    sum(1 for pic in pics if pic is not None)
                    for pics in self.__file_list
                )

    def __invalidate_playlist(self):
        self.__playlist_revision = uuid.uuid4().hex
        self.__playlist_items = None
        self.__playlist_positions = {}

    def get_playlist(self, revision=None):
        self.__refresh_cached_playlist()
        if self.__reload_files:
            self.__get_files()
        if self.__playlist_items is None:
            self.__build_playlist()
        positions = self.__playlist_positions
        current_index = min(
            (positions[pic.file_id] for pic in self.__current_pics
             if pic is not None and pic.file_id in positions),
            default=None,
        )
        result = {'revision': self.__playlist_revision, 'current_index': current_index}
        if revision != self.__playlist_revision:
            result['items'] = self.__playlist_items
        return result

    def __build_playlist(self):
        file_list = self.__file_list
        file_ids = [file_id for file_set in file_list for file_id in file_set]
        paths = self.__image_cache.get_file_paths(file_ids)
        items = []
        positions = {}
        for index, file_set in enumerate(file_list):
            for file_id in file_set:
                positions.setdefault(file_id, index)
            item_paths = [paths[file_id] for file_id in file_set if file_id in paths]
            if not item_paths:
                name = 'Unavailable file'
                relative_path = ''
            else:
                name = ' + '.join(os.path.basename(path) for path in item_paths)
                relative_path = ' + '.join(
                    os.path.relpath(path, self.__pic_dir) for path in item_paths
                )
            items.append({
                'index': index,
                'name': name,
                'path': relative_path,
            })
        self.__playlist_items = items
        self.__playlist_positions = positions

    def select_file(self, index, revision=None):
        self.__refresh_cached_playlist()
        if self.__reload_files:
            self.__get_files()
        if revision is not None and revision != self.__playlist_revision:
            raise ValueError('The playlist changed. Refresh it before choosing a photo.')
        if index < 0 or index >= len(self.__file_list):
            raise IndexError('Playlist item is out of range')
        self.__file_index = index
        self.__num_run_through = 0
        self.__library_start_id = None

    def go_to_library_folder(self, folder):
        if (
            self.subdirectory or self.__where_clauses or self.__reload_files
            or self.__image_cache.has_cache_changed()
        ):
            file_list = self.__query_files(self.__pic_dir, ())
        else:
            file_list = self.__file_list
        # Match the folder and its descendants in the order of the full library.
        prefix = os.path.join(self.__pic_dir, folder).rstrip(os.sep) + os.sep
        paths = self.__image_cache.get_file_paths(
            file_id for file_set in file_list for file_id in file_set
        )
        start_id = next(
            (file_id for file_set in file_list for file_id in file_set
             if paths.get(file_id, '').startswith(prefix) and os.path.isfile(paths[file_id])),
            None,
        )
        if start_id is None:
            raise ValueError('This folder has no playable files in the library')
        self.__subdirectory = ''
        self.__where_clauses.clear()
        self.__config['model']['location_filter'] = ''
        self.__config['model']['tags_filter'] = ''
        self.__set_file_list(file_list)
        self.__library_start_id = start_id
        return os.path.relpath(paths[start_id], self.__pic_dir)

    def get_current_pics(self):
        return self.__current_pics

    def delete_file(self):
        # delete the current pic. If it's a portrait pair then only the left one will be deleted
        pic = self.__current_pics[0]
        if pic is None:
            return None
        f_to_delete = pic.fname
        move_to_dir = os.path.expanduser(self.__deleted_pictures)
        # TODO should these os system calls be inside a try block
        # in case the file has been deleted after it started to show?
        if not os.path.exists(move_to_dir):
            os.system("mkdir {}".format(move_to_dir))  # problems with ownership using python func
        os.system("mv '{}' '{}'".format(f_to_delete, move_to_dir))  # and with SMB drives
        # find and delete record from __file_list
        for i, file_rec in enumerate(self.__file_list):
            if file_rec[0] == pic.file_id:  # database id TODO check that db tidies itself up
                self.__file_list.pop(i)
                self.__number_of_files -= 1
                self.__invalidate_playlist()
                break

    def __get_files(self, *, preserve_position=False):
        picture_dir = os.path.join(self.__pic_dir, self.subdirectory) if self.subdirectory else self.__pic_dir
        file_list = self.__query_files(picture_dir, self.__where_clauses.values())
        self.__set_file_list(file_list, preserve_position=preserve_position)

    def __query_files(self, picture_dir, filters):
        path = picture_dir.rstrip(os.sep).replace("'", "''")
        where_clause = " AND ".join([f"fname LIKE '{path}/%'", *filters])

        sort_list = []
        recent_n = self.get_model_config()["recent_n"]
        if recent_n > 0:
            sort_list.append("last_modified < {:.0f}".format(time.time() - 3600 * 24 * recent_n))

        # Always sort by folder first to keep files from same directory together
        sort_list.append("folder_name ASC")
        
        if self.shuffle:
            # When shuffling, randomize within each folder but keep folders together
            sort_list.append("RANDOM()")
        else:
            if self.__col_names is None:
                self.__col_names = self.__image_cache.get_column_names()  # do this once
            for col in self.__sort_cols.split(","):
                colsplit = col.split()
                if colsplit[0] in self.__col_names and (len(colsplit) == 1 or colsplit[1].upper() in ("ASC", "DESC")):
                    sort_list.append(col)
            sort_list.append("fname ASC")  # always finally sort on this in case nothing else to sort on or sort_cols is "" # noqa: E501
        sort_clause = ",".join(sort_list)

        return self.__image_cache.query_cache(where_clause, sort_clause)

    def __set_file_list(self, file_list, *, preserve_position=False):
        next_index = self.__resume_index(file_list) if preserve_position else 0
        self.__file_list = file_list
        self.__invalidate_playlist()
        self.__number_of_files = len(file_list)
        self.__file_index = next_index
        self.__reload_files = False
        if not preserve_position:
            self.__num_run_through = 0
            self.__just_reloaded = True

    def __resume_index(self, file_list):
        positions = {}
        for index, file_set in enumerate(file_list):
            for file_id in file_set:
                positions.setdefault(file_id, index)
        for pic in self.__current_pics:
            if pic is not None and pic.file_id in positions:
                return positions[pic.file_id] + 1
        # If the displayed photo was deleted, continue at the next surviving
        # item from the old playlist, including when playback was about to wrap.
        index = self.__file_index
        for file_set in self.__file_list[index:] + self.__file_list[:index]:
            for file_id in file_set:
                if file_id in positions:
                    return positions[file_id]
        return 0

    def __generate_random_string(self, length):
        random_bytes = os.urandom(length // 2)
        random_string = ''.join('{:02x}'.format(ord(chr(byte))) for byte in random_bytes)
        return random_string
