// --------------------------------------------------------
// Runtime support for projects imported from a plain p5.js sketch written
// in global mode (setup() / draw() calling createCanvas(), background(),
// width, ...). Used by the scaffolding appended to the imported sketch.js.
//
// - captureSetup() runs the sketch's setup() with createCanvas() captured :
//   its size gives the size of the tool's canvases, no canvas is created.
//   Style calls made there (colorMode, angleMode, background, ...) are
//   recorded and replayed on each tool canvas before drawing.
// - draw() runs the sketch's draw() with p5's global functions and
//   variables pointing to the p5 instance of the tool's canvas, so the
//   sketch code doesn't need to be rewritten with 'sketch.' prefixes.
// - the seed (randomSeed + noiseSeed) is managed here and saved with each
//   image (getData / setData), so an artwork can be drawn again.
// --------------------------------------------------------
const ImportedSketch =
{
  seed        : undefined,
  canvas      : null,       // {width, height, renderer} from the sketch's createCanvas()
  setupCalls  : [],         // [name, args] style calls made in setup(), replayed on the tool canvas

  // Not redirected to the tool canvas : canvas & loop management, and the
  // random generators (the global ones are seeded by newArtwork() / draw())
  NOT_REDIRECTED : new Set([
    'createCanvas', 'resizeCanvas', 'noCanvas', 'remove', 'loop', 'noLoop', 'redraw', 'isLooping',
    'frameRate', 'getTargetFrameRate', 'random', 'randomSeed', 'randomGaussian', 'noise',
    'noiseSeed', 'noiseDetail', 'print',
  ]),

  // Style calls of setup() replayed before drawing (setup() runs on the
  // global p5 instance, the drawing on another one)
  REPLAYED : [
    'angleMode', 'colorMode', 'rectMode', 'ellipseMode', 'imageMode', 'blendMode',
    'stroke', 'noStroke', 'fill', 'noFill', 'strokeWeight', 'strokeCap', 'strokeJoin',
    'textFont', 'textSize', 'textAlign', 'textStyle', 'textLeading', 'textWrap',
    'tint', 'noTint', 'smooth', 'noSmooth', 'background', 'clear',
  ],

  // Global variables pointing to the tool canvas while drawing (width and
  // height keep the size given to createCanvas() outside of drawing)
  VARIABLES : ['width', 'height', 'canvas', 'drawingContext', 'pixels'],

  // ----------------------------------------------------
  newArtwork(newSeed=false)
  {
    if (newSeed || this.seed === undefined)
      this.seed = Math.floor(Math.random() * 1000000000);
    this.seedGenerators();
  },

  // ----------------------------------------------------
  seedGenerators()
  {
    randomSeed(this.seed);
    noiseSeed(this.seed);
  },

  // ----------------------------------------------------
  getData()       { return {'seed' : this.seed}; },
  setData(data)   { if (data && Number.isFinite(data.seed)) this.seed = data.seed; },

  // ----------------------------------------------------
  // {canvasWidth, canvasHeight} for createUI()
  viewCanvas()
  {
    // p5's default canvas when the sketch doesn't call createCanvas()
    let c = this.canvas ?? {width: 100, height: 100};
    return {'canvasWidth' : c.width, 'canvasHeight' : c.height};
  },

  // ----------------------------------------------------
  captureSetup(fn)
  {
    let self = this;
    let record = (w, h, renderer) =>
    {
      self.canvas = {
        width     : Number.isFinite(w) ? Math.round(w) : 100,
        height    : Number.isFinite(h) ? Math.round(h) : 100,
        renderer  : renderer,
      };
      if (renderer === WEBGL)
        console.warn('ImportedSketch : the sketch asks for a WEBGL canvas, the tool draws on 2D canvases');
      self._setGlobal('width', self.canvas.width);
      self._setGlobal('height', self.canvas.height);
      return self._dummyElement();
    };

    let overrides = {
      'createCanvas' : record,
      'resizeCanvas' : (w, h) => record(w, h, self.canvas?.renderer),
      'noCanvas'     : () => {},
    };
    this.setupCalls = [];
    for (let name of this.REPLAYED)
    {
      let f = window[name];
      if (typeof f !== 'function') continue;
      overrides[name] = function(...args) { self.setupCalls.push([name, args]); return f.apply(this, args); };
    }

    return this._withGlobals(overrides, fn);
  },

  // ----------------------------------------------------
  async draw(sketch, fn)
  {
    let overrides = {};
    for (let name of this._redirectedNames())
      overrides[name] = sketch[name].bind(sketch);
    overrides['loadPixels'] = (...args) => { sketch.loadPixels(...args); this._setGlobal('pixels', sketch.pixels); };
    for (let name of this.VARIABLES)
      overrides[name] = sketch[name];

    sketch.push();
    try
    {
      for (let [name, args] of this.setupCalls)
        sketch[name](...args);

      this.seedGenerators();
      await this._withGlobals(overrides, fn);
    }
    finally
    {
      sketch.pop();
    }
  },

  // ----------------------------------------------------
  // Runs fn() with some window properties replaced, restored afterwards
  // (also when fn() throws or returns a promise)
  _withGlobals(overrides, fn)
  {
    let saved = Object.keys(overrides).map(name => [name, Object.getOwnPropertyDescriptor(window, name)]);
    let restore = () =>
    {
      for (let [name, desc] of saved)
      {
        if (desc) Object.defineProperty(window, name, desc);
        else delete window[name];
      }
    };

    let result;
    try
    {
      for (let name in overrides)
        this._setGlobal(name, overrides[name]);
      result = fn();
    }
    catch(e)
    {
      restore();
      throw e;
    }

    if (result instanceof Promise)
      return result.finally(restore);
    restore();
    return result;
  },

  // ----------------------------------------------------
  _setGlobal(name, value)
  {
    Object.defineProperty(window, name, {value, writable:true, configurable:true, enumerable:true});
  },

  // ----------------------------------------------------
  // p5 functions bound in the global scope, drawing ones redirected
  _redirectedNames()
  {
    if (this.__names) return this.__names;
    this.__names = [];
    for (let name of Object.getOwnPropertyNames(p5.prototype))
    {
      if (name.startsWith('_') || this.NOT_REDIRECTED.has(name) || name === 'loadPixels') continue;
      let desc = Object.getOwnPropertyDescriptor(p5.prototype, name);
      if (!desc || typeof desc.value !== 'function') continue;
      if (typeof window[name] !== 'function') continue;
      this.__names.push(name);
    }
    return this.__names;
  },

  // ----------------------------------------------------
  // Returned by the captured createCanvas() : chained calls like
  // createCanvas(w,h).parent('x') do nothing
  _dummyElement()
  {
    let proxy = new Proxy(function(){}, {
      get : (target, prop) =>
      {
        if (prop === 'elt') return document.createElement('canvas');
        if (prop === 'then' || typeof prop === 'symbol') return undefined;
        return proxy;
      },
      apply : () => proxy,
    });
    return proxy;
  },
};
