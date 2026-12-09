# SPDX-License-Identifier: GPL-3.0-or-later

from calibre.customize import InterfaceActionBase


class ForumWatches(InterfaceActionBase):
    name = 'Forum Watches'
    description = 'Checks watched XenForo threads for new chapter markers and sends them to FanFicFare.'
    author = 'OpenAI'
    supported_platforms = ['windows', 'osx', 'linux']
    version = (1, 7, 0)
    minimum_calibre_version = (8, 0, 0)
    actual_plugin = 'calibre_plugins.forum_watches.action:WatchesAction'
