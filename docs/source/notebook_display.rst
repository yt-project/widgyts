.. _notebook_display:

Notebook Display
================

Importing ``widgyts`` in IPython or Jupyter changes how yt objects display in
notebook output:

* yt datasets and data objects display as HTML summaries instead of their
  one-line text representation.
* The interactive viewer returned by ``.display()`` also includes a static PNG
  of its initial view, so notebooks still show an image where widgets cannot
  be rendered.

Both can be turned off; see :ref:`turning_off_display`.

The summaries are plain HTML and SVG with no JavaScript, so they look the same
in JupyterLab, Notebook 7, VS Code, nbviewer, GitHub and Sphinx, and they
survive a kernel restart. Displaying an object never reads data or builds the
index: the summary only shows what yt already has in memory, and fills in
more once you have loaded it.

Datasets
--------

A dataset's summary shows its simulation time, geometry, domain edges and
width, root grid dimensions and periodicity, its cosmology if it has one, and
its parameters, with a diagram of the domain:

.. jupyter-execute::

   import widgyts
   from yt.testing import fake_amr_ds

   ds = fake_amr_ds(fields=["density"], units=["g/cm**3"])
   ds

Once the index is built (by reading data, or by accessing ``ds.index``), the
summary adds the grid hierarchy (grids and cells per level), the on-disk
fields and the number of derived fields, and a diagram of the hierarchy:

.. jupyter-execute::

   ds.index
   ds

Large or deep hierarchies are drawn as a map of the finest level, with an
inset zoomed on the most refined region, or as a nesting diagram on a log
scale when the refinement spans many orders of magnitude.

Data Objects
------------

Spheres, regions, rays, slices, projections, covering grids, grid patches and
other data objects get a summary of the arguments they were created with and a
diagram of where they sit in the domain:

.. jupyter-execute::

   sp = ds.sphere("c", (0.2, "code_length"))
   sp

The diagram is drawn on whichever of the x–y, y–z and z–x planes shows the
object best: a ray along z, for instance, is drawn on the y–z plane rather
than as a single point. Slices and projections are drawn from the side, with
arrows along the line of sight for projections.

Objects built from other objects show how they combine. An object with a
``data_source`` shows that source as a dashed outline, and boolean objects
(``a & b``, ``a | b``, ``a - b``, ``a ^ b``, and the ``ds.intersection`` and
``ds.union`` containers) draw the region they actually select, with each
member outlined:

.. jupyter-execute::

   region = ds.r[0.1:0.4, 0.2:0.9, :]
   region - sp

Once you read a field, the summary lists the fields in memory, with their
size, memory use, range and units. It also shows what the selection covers:
the number of cells, an estimate of the memory each field takes, and the grids
touched on each refinement level (or, for particle and octree datasets, the
number of data files or domains):

.. jupyter-execute::

   sp["gas", "density"]
   sp

Fields whose extrema you have already computed with ``sp.min()``, ``sp.max()``
and similar are listed with their range even when they are not held in memory.

The Viewer's Static Image
-------------------------

Viewers created with ``.display()`` (for example,
``ds.r[:, :, 0.5].display()``) are live widgets. Saved notebooks viewed on
GitHub or nbviewer, converted with nbconvert, or opened without a running
kernel cannot show live widgets, so the viewer also includes a static PNG of
its initial view in the notebook output. Interactive frontends still show the
widget; the image is only used where the widget cannot be rendered. Panning
and zooming in the widget does not update the image.

The image adds to the size of the saved notebook and to the time it takes to
display each viewer; see below to turn it off.

.. _turning_off_display:

Turning These Off
-----------------

To go back to yt's plain text representations:

.. code:: python

   widgyts.disable_rich_repr()

and ``widgyts.enable_rich_repr()`` turns them back on. To get the summaries
without importing ``widgyts`` in your own code, load the IPython extension,
or add ``widgyts`` to ``c.InteractiveShellApp.extensions`` in your IPython
profile to load it in every session:

.. code:: ipython

   %load_ext widgyts

To stop including the static image in viewers:

.. code:: python

   widgyts.disable_png_fallback()

``widgyts.enable_png_fallback()`` turns it back on. To override this setting
for a single viewer, set ``include_png`` to ``True`` or ``False`` before it is
displayed:

.. code:: python

   viewer = ds.r[:, :, 0.5].display()
   viewer.include_png = False
   viewer
