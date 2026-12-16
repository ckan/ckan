.. _stats:

===============
Stats Extension
===============

CKAN's stats extension analyzes your CKAN database and displays several tables
and graphs with statistics about your site, including:

* Total number of datasets
* Dataset revisions per week
* Top-rated datasets
* Most-edited Datasets
* Largest groups
* Top tags
* Users owning most datasets

.. seealso::

  CKAN's :ref:`built-in page view tracking feature <tracking>`, which tracks
  visits to pages.

.. seealso::

 `ckanext-googleanalytics <https://github.com/ckan/ckanext-googleanalytics>`_
    A CKAN extension that integrates Google Analytics into CKAN.


Enabling the Stats Extension
============================

To enable the stats extension add ``activity`` and ``stats`` to the
:ref:`ckan.plugins` option in your CKAN config file, for example::

  ckan.plugins = activity stats

Stats uses the activity table. On a new installation initialize the database
after enabling both plugins. On an existing installation run
``ckan db upgrade`` after enabling them. See :ref:`database management` for
details.

Viewing the Statistics
======================

To view the statistics reported by the stats extension, visit the ``/stats``
page, for example: https://demo.ckan.org/stats
