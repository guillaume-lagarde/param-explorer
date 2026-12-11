class ParamExplorer
{
    static __LOG__          = false;
    static BATCH_SIZE_MAX   = 10;
    static PARAMETERS_TYPE  = ['float', 'integer', 'choice'];

    constructor(id,opts={})
    {
        this.id         = `paramexplorer-${id}`;
        this.session_id = getSessionId(id);
        this.batch_size = opts.batch_size??1;
        this.parameters = {};
        this.reset();
        if (ParamExplorer.__LOG__)
            console.log(`ParamExplorer constructor, session id=${this.session_id}`);
    }

    reset()
    {
        this.batch_index        = 0;
        this.batch_parameters   = [];
        this.batch_metadata     = [];
        this.batch_running      = false; 
        return this;
    }

    setParameters(parameters)
    {
        this.parameters = {};
        for (let name in parameters)
        {
            // Validate parameters
            if (this._validateParameter(parameters[name], name))
            {
                // Add freeze property
                 // TODO : better "copy" here instead of ... operator ? 
                this.parameters[name]= {...parameters[name], 'freeze' : false};
            }
        }
        if (ParamExplorer.__LOG__)
            console.log(this.parameters);
        return this;
    }

    finalize()
    {
        console.log("ParamExplorer.finalize()");

        // used in manual mode
        this.agentRandom = new RLRandomAgentPython(this);

        // Used in batch / exploration mode
        this.agents = new Map();
        this.agents.set("Agent Random",      new RLRandomAgentPython(this));
        this.agents.set("Agent CMA-ES",      new RLCMAAgentPython(this));
        this.agents.set("Agent Gaussian",    new RLGaussianAgentPython(this));
        this.agents.set("Agent Open-ended",    new RLOpenEndedAgentPython(this));

        // Set
        this.setAgent("Agent Random"); // default selected agent here
        return this;
        
    }

    setAgent(agentId)
    {
        this.currentAgentId = agentId;
        this.agent = this.agents.get(agentId);
    }

    async changeAgent(agentId)
    {
        // Call to server
        this.setAgent(agentId);
        await call('agent/change', {
            'id'                : this.id,
            'session_id'        : this.session_id,
            'agent_name'        : this.agent.name,
            'parameters_def'    : this.getParametersDef()
        });
        return this;
    }

    updateUserObj(obj)
    {
        for (let name in this.parameters)
        {
            let param = this.parameters[name];
            // Parameters declared with a 'path' are resolved on each access,
            // they never depend on the object returned by setupArtwork()
            if (ParamExplorer.hasPath(param)) continue;
            if (param.obj!=globalThis) param.obj = obj;
        }
    }

    // --------------------------------------------------------
    // Value accessors
    //
    // A parameter can address its variable in two ways :
    // - legacy : 'obj' (an object reference), value is obj[name]
    // - 'path'  : a JS expression resolved on each access (e.g. 'scene.hyper'),
    //             value is <path>[prop]. An empty path ('') targets a variable
    //             of the global scope, including top-level 'let' declarations
    //             (which are not properties of globalThis).
    //   'prop' (optional) is the property / variable name when it differs
    //   from the parameter key.
    // --------------------------------------------------------
    static _accessorsCache = new Map();
    static _warned = new Set();

    static hasPath(param)
    {
        return typeof param?.path === 'string';
    }

    static _compile(key, args, body)
    {
        let fn = ParamExplorer._accessorsCache.get(key);
        if (!fn)
        {
            fn = new Function(...args, body);
            ParamExplorer._accessorsCache.set(key, fn);
        }
        return fn;
    }

    static _warnOnce(key, msg)
    {
        if (ParamExplorer._warned.has(key)) return;
        ParamExplorer._warned.add(key);
        console.warn(msg);
    }

    static resolvePath(path)
    {
        try
        {
            return ParamExplorer._compile(`get:${path}`, [], `return (${path});`)();
        }
        catch (e)
        {
            return undefined;
        }
    }

    static getParamValue(param, name)
    {
        if (!ParamExplorer.hasPath(param))
            return param.obj ? param.obj[name] : undefined;

        let prop = param.prop ?? name;
        if (param.path === '')
        {
            try { return ParamExplorer._compile(`gget:${prop}`, [], `return ${prop};`)(); }
            catch (e)
            {
                ParamExplorer._warnOnce(`g:${prop}`, `ParamExplorer : global variable '${prop}' not found (parameter '${name}')`);
                return undefined;
            }
        }

        let target = ParamExplorer.resolvePath(param.path);
        if (target == null)
        {
            ParamExplorer._warnOnce(`p:${param.path}:${name}`, `ParamExplorer : path '${param.path}' not found (parameter '${name}')`);
            return undefined;
        }
        return target[prop];
    }

    static setParamValue(param, name, value)
    {
        if (!ParamExplorer.hasPath(param))
        {
            if (param.obj) param.obj[name] = value;
            else console.warn(`error updating value for ${name}, 'obj' not defined`);
            return;
        }

        let prop = param.prop ?? name;
        if (param.path === '')
        {
            try { ParamExplorer._compile(`gset:${prop}`, ['__v__'], `${prop} = __v__;`)(value); }
            catch (e)
            {
                ParamExplorer._warnOnce(`gs:${prop}`, `ParamExplorer : cannot set global variable '${prop}' (parameter '${name}') : ${e.message}`);
            }
            return;
        }

        let target = ParamExplorer.resolvePath(param.path);
        if (target == null)
        {
            ParamExplorer._warnOnce(`p:${param.path}:${name}`, `ParamExplorer : path '${param.path}' not found (parameter '${name}')`);
            return;
        }
        target[prop] = value;
    }

    getValue(name)
    {
        let param = this.parameters[name];
        return param ? ParamExplorer.getParamValue(param, name) : undefined;
    }

    setValue(name, value)
    {
        let param = this.parameters[name];
        if (param) ParamExplorer.setParamValue(param, name, value);
    }

    beginUseAgentRandom()
    {
        this.agentSaved = this.agent;
        this.agent = this.agentRandom;
        return this;
    }

    endUseAgentRandom()
    {
        this.agent = this.agentSaved;
        return this;
    }

    run()
    {
        if (!this.batch_running)
            this.batch_running = true;
        return this;
    }

    isRunning()
    {
        return this.batch_running;
    }

    async play(batch_size=1, opts={})
    {
        if (!this.batch_running) return this;
        if (ParamExplorer.__LOG__)
        {
            console.group(`paramExplorer.play()`)
        }

        // Limit batch size
        this.batch_size = Math.max(1,Math.min(batch_size,ParamExplorer.BATCH_SIZE_MAX));
        if (this.agent)
        {
            // Agent play
            // returns new values (only) + metadata
            let agent_results = await this.agent.play(opts);
            if (ParamExplorer.__LOG__)
            {
                console.log(`— Agent "${this.agent.name}" results`, agent_results);
                console.log(agent_results.parameters);
                console.log(agent_results.metadata);
            }

            // Apply values to parameters
            for (let name in agent_results.parameters)
            {
                if (!this.parameters[name]) continue;
                this.setValue(name, agent_results.parameters[name]);
                if (ParamExplorer.__LOG__)
                    console.log(`updating value for ${name} to ${agent_results.parameters[name]}`)
            }

            // Log
            if (ParamExplorer.__LOG__)
            {
                console.log('— Parameters', this.parameters);
                console.groupEnd();
            }

            return agent_results;
        }

        if (ParamExplorer.__LOG__)
        {
            console.log('agent not set ?!!');
            console.groupEnd();
        }

        return null;
    }

    // Copy & Accumulate parameters in batch_parameters
    step(opts={})
    {
        if (!this.batch_running) return;

        // Save
        // batch_parameters have to be validated with a score
        this.batch_parameters.push( this.copyParametersWithValues(opts) );

        // Agent metadata during play()
        this.batch_metadata.push( opts.metadata??{} );

        // Next
        this.batch_index++;
        if (this.batch_index<this.batch_size)
        {
            if (isFunction(opts.done))  opts.done(this.batch_index, this.batch_size);
        }
        else 
        {
            this.batch_running = false;
            if (isFunction(opts.finished))  
                opts.finished()
        }
    }

    async update()
    {
        if (ParamExplorer.__LOG__)
        {
            console.group(`ParamExplorer.update()`);
            console.log(`loading data for id="${this.id}" and session_id="${this.session_id}"`)
        }

        let result = await call('load_data', {'id': this.id, 'session_id':this.session_id});
        if (result.status == "ok")
        {
            if (this.agent)
            {
                if (ParamExplorer.__LOG__)
                    console.log(`updating agent "${this.agent.name}" on ${result.imagesInfos.length} image(s)`);
                await this.agent.update(result.imagesInfos);
            }
        }
        if (ParamExplorer.__LOG__)
            console.groupEnd();
    }


    async updateScore(image_id, score, opts={})
    {
        if (ParamExplorer.__LOG__)
            console.group(`ParamExplorer.updateScore(${image_id}, ${score})`);

        let data = 
        {
            'id'                : this.id,
            'session_id'        : this.session_id,
            'image_id'          : image_id, 
            'score'             : score
        };

        let result = await call('update_score', data);
        if (ParamExplorer.__LOG__)
            console.log("result=", result);

        if (result.status == "ok")
        {
            // Update
            if (ParamExplorer.__LOG__)
                console.log("updateSCORE OK");

            let imageInfos = result.image_infos;
            await this.agent.update(imageInfos);

            // Call user function
            if (isFunction(opts.done)) 
                opts.done();
        }

        if (ParamExplorer.__LOG__)
            console.groupEnd();
    }

    async save(opts={})
    {
        let result = await call('save', {
            'id'                : this.id,
            'session_id'        : this.session_id,
            'batch_parameters'  : this.batch_parameters,
            'batch_metadata'    : this.batch_metadata
        });

        if (ParamExplorer.__LOG__)
        {
            console.log(`ParamExplorer.save() ${result.status}`);
            if (result.status=='error') console.log(result.message)
        }
        
        if (result.status === 'ok') 
        {
            this.reset();    // or at least: this.batch_parameters = []; this.batch_index = 0;
            console.log("ParamExplorer.save() done");
        }

        // Call use func
        if (isFunction(opts.done)) opts.done( result.status )
    }

    async saveSingle(parametersValues, score, metadata={})
    {
        parametersValues['score'] = score;

        let result = await call('save', {
            'id'                : this.id,
            'session_id'        : this.session_id,
            'batch_parameters'  : [parametersValues],
            'batch_metadata'    : [metadata]
        });


        if (ParamExplorer.__LOG__)
        {
            console.log(`ParamExplorer.saveSingle() ${result.status}`);
            if (result.status=='error') console.log(result.message)
        }

        if (result.status == "ok")
        {
            let imagesIds = result.images_ids;
            return imagesIds[0];
        }

        return null;
    }

    _validateParameter(param, name)
    {
        // Mandatory fields
        // TODO : include log when failing
        if ('type' in param === false) 
            return false;

        // Types supported
        if (ParamExplorer.PARAMETERS_TYPE.includes(param.type) === false) 
            return false;

        // Fine tune check
        // float -> range is mandatory
        if ((param.type == 'float' || param.type == 'integer') && Array.isArray(param.range)==false)
        {
            console.warn(`_validateParameter(${name}), 'range' is mandatory for type '${param.type}'`);
            return false;
        }

        // choice -> values is mandatory
        if (param.type == 'choice' && Array.isArray(param.choices)==false)
        {
            console.warn(`_validateParameter(${name}), 'choices' is mandatory for type 'choice'`);
            return false;
        }

        // Path-based parameters : resolved on each access, no 'obj' needed
        if ('path' in param)
        {
            if (typeof param.path !== 'string')
            {
                console.warn(`_validateParameter(${name}), 'path' must be a string`);
                return false;
            }
            return true;
        }

        // Check for obj
        if (param.obj === undefined)
        {
            param.obj = globalThis; // globalThis = objet le plus haut en JS
            console.warn(`_validateParameter(${name}), obj was undefined, setting to globalThis`);
        }

        return true;
    }

    copyParametersWithValues(opts={})
    {
        // Copy parameters
        let parametersCopy = {}            
        for (let name in this.parameters)
        {
            // TODO : do we need to copy obj && freeze here ? 
            parametersCopy[name]            = {...this.parameters[name]};
            
            // Grab the value
            parametersCopy[name]['value']   = this.getValue(name);

            // Remove unnecessary informations
            // TODO : type dependance of properties
            let propsRemove = opts.propsRemove??['obj', 'path', 'prop', 'labels-range', 'labels'];
            //propsRemove.forEach( p => parametersCopy[name][p]=undefined )
            propsRemove.forEach( p => delete parametersCopy[name][p] )
        }

        // Save image
        if (opts.canvas)
        {
            parametersCopy['image_data']        = opts.canvas.toDataURL("image/jpeg").split(';base64,')[1];
            parametersCopy['image_timestamp']   = Date.now();
        }
        return parametersCopy;
    }

    getParametersDef()
    {
        let parametersCopy = this.copyParametersWithValues();
        for (let name in parametersCopy)
            delete parametersCopy[name]['value'];
        return parametersCopy;
    }

    createGroups(groups=[])
    {
        this.groups = groups;
        return this;
    }
}